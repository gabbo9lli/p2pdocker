import base64
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa, padding
import hashlib

import os, socket, requests, threading, random
from flask import Flask, render_template_string, request, send_from_directory
from flask_socketio import SocketIO, emit

# --- GENERAZIONE CHIAVI ALL'AVVIO ---
private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
public_key = private_key.public_key()

app = Flask(__name__)
socketio = SocketIO(app, cors_allowed_origins="*")

# --- CONFIGURAZIONE ---
MY_HOSTNAME = socket.gethostname()
MY_PORT = 5000
MY_URL = f"http://{MY_HOSTNAME}:{MY_PORT}"
BOOTNODE_URL = os.getenv("BOOTNODE_URL", None)

peers = set()       # I miei vicini diretti
known_hosts = set() # Tutti gli host di cui ho sentito parlare
messages = []       # Cache dei messaggi gossip

import time

# --- CONFIGURAZIONE BLOCKCHAIN ---
DIFFICULTY = 4  # Numero di zeri iniziali richiesti nell'hash (es: 0000...)
mempool = []    # Messaggi in attesa
blockchain = [] # Lista dei blocchi confermati

class Block:
    def __init__(self, index, transactions, previous_hash, nonce=0):
        self.index = index
        self.timestamp = time.time()
        self.transactions = transactions
        self.previous_hash = previous_hash
        self.nonce = nonce
        self.hash = self.compute_hash()

    def compute_hash(self):
        """Calcola l'hash SHA-256 del contenuto del blocco"""
        block_string = f"{self.index}{self.timestamp}{self.transactions}{self.previous_hash}{self.nonce}"
        return hashlib.sha256(block_string.encode()).hexdigest()

    def mine(self):
        """Esegue la Proof of Work"""
        while not self.hash.startswith('0' * DIFFICULTY):
            self.nonce += 1
            self.hash = self.compute_hash()
        return self
    
def mining_loop():
    global mempool, blockchain
    print(f"[{MY_HOSTNAME}] Entrato nel mining_loop") # Verifica iniziale
    while True:
        if len(mempool) >= 3:  # Minimo 3 messaggi per creare un blocco
            print(f"[{MY_HOSTNAME}] Inizio mining di un nuovo blocco...")
            
            last_hash = blockchain[-1].hash if blockchain else "0"
            new_block = Block(len(blockchain), list(mempool), last_hash)
            
            # La CPU lavora qui (PoW)
            mined_block = new_block.mine()
            
            # Quando trova il blocco, lo aggiunge e svuota la mempool
            blockchain.append(mined_block)
            mempool = []
            
            print(f"[{MY_HOSTNAME}] Blocco minato! Hash: {mined_block.hash}")
            
            # Notifica la dashboard via WebSocket
            socketio.emit('new_block', {
                "hash": mined_block.hash,
                "tx_count": len(mined_block.transactions),
                "nonce": mined_block.nonce
            })
            
            # In una rete reale, qui dovresti propagare il blocco agli altri peer
        time.sleep(5)

# Esportiamo la chiave pubblica in formato stringa per inviarla via rete
def get_public_key_str():
    pem = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return pem.decode('utf-8')

def sign_message(text):
    """Firma un testo e restituisce la firma in base64"""
    signature = private_key.sign(
        text.encode(),
        padding.PKCS1v15(),
        hashes.SHA256()
    )
    return base64.b64encode(signature).decode('utf-8')

def verify_signature(text, signature_b64, public_key_pem):
    """Verifica se la firma è valida per quel testo"""
    try:
        pub_key = serialization.load_pem_public_key(public_key_pem.encode())
        signature = base64.b64decode(signature_b64)
        pub_key.verify(
            signature,
            text.encode(),
            padding.PKCS1v15(),
            hashes.SHA256()
        )
        return True
    except Exception:
        return False

# --- LOGICA P2P DECENTRALIZZATA ---

def discover_peers():
    """Fase di Bootstrap e Peer Exchange"""
    target = BOOTNODE_URL if BOOTNODE_URL else None
    if target:
        try:
            print(f"[{MY_HOSTNAME}] Tentativo di peering con {target}")
            res = requests.post(f"{target}/register", json={"url": MY_URL}, timeout=5)
            initial_peers = res.json().get("peers", [])
            for p in initial_peers:
                if p != MY_URL:
                    peers.add(p)
            
            # Notifica la dashboard locale
            socketio.emit('update_data', {'peers': list(peers)})
        except Exception as e:
            print(f"Errore discovery: {e}")

def pex_maintenance():
    """Mantiene la maglia viva scambiando peer ogni 10 secondi"""
    while True:
        if peers:
            # Scegli un peer a caso e chiedigli i suoi vicini
            target = random.choice(list(peers))
            try:
                res = requests.get(f"{target}/peers", timeout=2)
                remote_peers = res.json().get("peers", [])
                for p in remote_peers:
                    if p != MY_URL and len(peers) < 5: # Limite di 5 vicini per nodo
                        peers.add(p)
                socketio.emit('update_data', {'peers': list(peers)})
            except:
                peers.discard(target) # Rimuovi se offline
        threading.Event().wait(10)

# --- ROTTE API ---

@app.route('/register', methods=['POST'])
def register():
    """Un nuovo nodo vuole connettersi a me"""
    client_url = request.json.get("url")
    if client_url and client_url != MY_URL:
        peers.add(client_url)
        socketio.emit('update_data', {'peers': list(peers)})
    return {"status": "ok", "peers": list(peers)}

@app.route('/peers', methods=['GET'])
def get_peers():
    """Restituisce la mia lista di vicini (Peer Exchange)"""
    return {"peers": list(peers)}

# Rotta per la Dashboard (Iniezione di nuovi messaggi)
@app.route('/inject', methods=['POST'])
def inject():
    """Riceve testo dalla UI, firma il messaggio e lo lancia nella mesh"""
    text = request.json.get('text')
    if not text:
        return {"status": "error", "message": "Testo vuoto"}, 400

    # Creazione del pacchetto sicuro
    data = {
        "id": hashlib.sha256(f"{time.time()}{text}{MY_HOSTNAME}".encode()).hexdigest(),
        "text": text,
        "signature": sign_message(text),
        "pub_key": get_public_key_str(),
        "sender": MY_HOSTNAME
    }
    
    # Inserisce nella mempool locale e propaga agli altri
    return process_gossip(data)

# Rotta P2P (Ricezione dagli altri nodi)
@app.route('/gossip', methods=['POST'])
def gossip():
    """Riceve messaggi già firmati da altri nodi"""
    data = request.json
    
    # VERIFICA CRITTOGRAFICA OBBLIGATORIA
    if not verify_signature(data.get('text'), data.get('signature'), data.get('pub_key')):
        print(f"[{MY_HOSTNAME}] Rifiutato messaggio non autorizzato!")
        return {"status": "error", "message": "Firma non valida"}, 401

    return process_gossip(data)

def process_gossip(data):
    """Logica comune di archiviazione e propagazione"""
    msg_id = data['id']
    
    # Evita duplicati (Mempool e Blockchain)
    if msg_id not in [m['id'] for m in mempool] and msg_id not in [tx['id'] for b in blockchain for tx in b.transactions]:
        mempool.append(data)
        socketio.emit('mempool_update', {"count": len(mempool)})
        
        # Propagazione P2P ai vicini della Mesh
        for p in list(peers):
            threading.Thread(target=lambda url=p: requests.post(f"{url}/gossip", json=data, timeout=2)).start()
        
        return {"status": "ok", "id": msg_id}, 200
    
    return {"status": "already_known"}, 200

# --- DASHBOARD REAL-TIME ---

@app.route('/')
def index():
    return render_template_string(HTML_DASHBOARD, name=MY_HOSTNAME)

@socketio.on('connect')
def handle_connect():
    emit('update_data', {'peers': list(peers)})

# --- HTML DASHBOARD (Versione corretta con Vis.js) ---
HTML_DASHBOARD = """
<!DOCTYPE html>
<html>
<head>
    <title>P2P Mesh Monitor</title>
    <script src="https://cdn.socket.io/4.7.2/socket.io.min.js"></script>
    <script src="https://unpkg.com/vis-network/standalone/umd/vis-network.min.js"></script>
    <style>
        body { font-family: sans-serif; background: #121212; color: white; margin: 0; }
        #network-map { width: 100%; height: 60vh; background: #000; }
        .info { padding: 20px; background: #222; border-top: 2px solid #444; }
        #log { height: 100px; overflow-y: auto; background: #111; padding: 10px; font-family: monospace; color: #00ff00; }
    </style>
</head>
<body>
    <div id="network-map"></div>
    <div class="info">
        <h3>Node: {{ name }} | Connections: <span id="count">0</span></h3>
        <div id="log"></div>
        <input id="text" placeholder="Invia messaggio alla maglia..." style="padding:10px; width:300px;">
        <button onclick="sendMessage()">Invia Gossip</button>
    </div>

    <div class="grid">
        <div class="card">
            <h3>Mempool (In attesa): <span id="mem-count">0</span></h3>
            <div id="mempool-list"></div>
        </div>
        <div class="card">
            <h3>Blockchain (Blocchi Confermati)</h3>
            <div id="blockchain-log" style="font-family: monospace; font-size: 0.8em; color: #ffcc00;"></div>
        </div>
    </div>

    <script>
        var nodes, edges, network;
        var socket = io();

        window.onload = function() {
            nodes = new vis.DataSet([]);
            edges = new vis.DataSet([]);
            var container = document.getElementById('network-map');
            network = new vis.Network(container, {nodes: nodes, edges: edges}, {
                nodes: { shape: 'dot', size: 15, font: {color:'#fff'} },
                physics: { stabilization: true }
            });

            socket.on('update_data', function(msg) {
                document.getElementById('count').innerText = msg.peers.length;
                // Aggiungi me stesso
                if(!nodes.get('me')) nodes.add({id: 'me', label: 'IO', color: '#ff4444'});
                
                msg.peers.forEach(p => {
                    let id = p.replace('http://', '');
                    if(!nodes.get(id)) {
                        nodes.add({id: id, label: id});
                        edges.add({from: 'me', to: id});
                    }
                });
            });

            socket.on('new_message', function(msg) {
                const log = document.getElementById('log');
                log.innerHTML += `<div>> ${msg.text}</div>`;
                log.scrollTop = log.scrollHeight;
            });
        };

        function sendMessage() {
            const input = document.getElementById('text');
            const val = input.value;
            if(!val) return;

            console.log("Iniezione messaggio sicuro...");
            
            fetch('/inject', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({ text: val }) // Inviamo solo il testo, il nodo metterà la firma
            })
            .then(response => {
                if(response.status === 401) alert("Errore: Firma rifiutata!");
                return response.json();
            })
            .then(data => {
                console.log("Risposta server:", data);
                input.value = '';
            })
            .catch(err => console.error("Errore di rete:", err));
        }
    </script>

    <script>
        socket.on('mempool_update', function(data) {
            document.getElementById('mem-count').innerText = data.count;
        });

        socket.on('new_block', function(block) {
            const bLog = document.getElementById('blockchain-log');
            bLog.innerHTML = `<div>📦 Blocco #${nodes.get('me') ? 'Mined' : 'Recv'}<br>
                            Hash: ${block.hash.substr(0,15)}...<br>
                            Nonce: ${block.nonce}<br>
                            Transazioni: ${block.tx_count}</div><hr>` + bLog.innerHTML;
        });
    </script>
</body>
</html>
"""

if __name__ == '__main__':
    threading.Thread(target=discover_peers, daemon=True).start()
    threading.Thread(target=pex_maintenance, daemon=True).start()

    # IMPORTANTE: Avvio del loop di mining
    mining_thread = threading.Thread(target=mining_loop, daemon=True)
    mining_thread.start()
    print(f"[{MY_HOSTNAME}] Mining thread avviato correttamente.")

    # Avvio del server (questo blocco è bloccante, quindi i thread sopra devono essere daemon)
    socketio.run(app, host='0.0.0.0', port=MY_PORT, allow_unsafe_werkzeug=True)