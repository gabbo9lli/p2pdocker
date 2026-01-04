import os, socket, requests, threading, time, hashlib, json, base64, dns.resolver
from flask import Flask, render_template_string, request, jsonify
from flask_socketio import SocketIO, emit
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa, padding

app = Flask(__name__)
# Gestione asincrona con eventlet per prestazioni WebSocket migliori
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='eventlet')

# --- CONFIGURAZIONE ---
MY_HOSTNAME = socket.gethostname()
MY_URL = f"http://{MY_HOSTNAME}:5000"
SERVICE_NAME = os.getenv("SERVICE_NAME", "node")

peers = set()
blockchain = []
mempool = []
peer_hashes = {}

# --- CRITTOGRAFIA (Identità del Nodo) ---
private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
public_key_pem = private_key.public_key().public_bytes(
    encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo
).decode('utf-8')

def sign_message(text):
    signature = private_key.sign(text.encode(), padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(signature).decode('utf-8')

def verify_signature(text, signature_b64, pub_key_pem):
    try:
        pub_key = serialization.load_pem_public_key(pub_key_pem.encode())
        signature = base64.b64decode(signature_b64)
        pub_key.verify(signature, text.encode(), padding.PKCS1v15(), hashes.SHA256())
        return True
    except: return False

# --- CLASSE BLOCCO ---
class Block:
    def __init__(self, index, transactions, previous_hash, nonce=0, timestamp=None, hash=None):
        self.index = index
        self.timestamp = timestamp or time.time()
        self.transactions = transactions
        self.previous_hash = previous_hash
        self.nonce = nonce
        self.hash = hash or self.calculate_hash()

    def calculate_hash(self):
        content = f"{self.index}{self.timestamp}{json.dumps(self.transactions)}{self.previous_hash}{self.nonce}"
        return hashlib.sha256(content.encode()).hexdigest()

# --- LOGICA DI RETE ---
def discover_peers():
    while True:
        try:
            answers = dns.resolver.resolve(SERVICE_NAME, 'A')
            found_any = False
            for ip in answers:
                url = f"http://{ip.to_text()}:5000"
                if url != MY_URL and url not in peers:
                    peers.add(url)
                    found_any = True
            if found_any:
                print(f"[{MY_HOSTNAME}] Peer aggiornati: {list(peers)}")
        except Exception as e:
            print(f"[{MY_HOSTNAME}] Ricerca peer in corso...")
        time.sleep(5) # Riduciamo a 5 secondi per un bootstrap più rapido

def broadcast(endpoint, data):
    for p in list(peers):
        print(f"[{MY_HOSTNAME}] {p}{endpoint} {data}")
        threading.Thread(target=lambda u=p: requests.post(f"{u}{endpoint}", json=data, timeout=2)).start()

# --- ROTTE API & WEBSOCKET ---
@socketio.on('connect')
def on_connect():
    # Invia lo stato attuale appena l'utente apre la pagina
    emit('mempool_update', len(mempool))
    emit('blockchain_update', len(blockchain))

@app.route('/inject', methods=['POST'])
def inject():
    text = request.json.get('text')
    data = {
        "id": hashlib.sha256(f"{time.time()}{text}".encode()).hexdigest(),
        "text": text, 
        "signature": sign_message(text), 
        "pub_key": public_key_pem
    }
    # Gestisce localmente e poi propaga
    return handle_gossip_logic(data)

@app.route('/gossip', methods=['POST'])
def gossip_api():
    return handle_gossip_logic(request.json)

def handle_gossip_logic(data):
    global mempool
    if not verify_signature(data['text'], data['signature'], data['pub_key']):
        return "Unauthorized", 401
    
    if data['id'] not in [m['id'] for m in mempool]:
        mempool.append(data)
        # PUSH WEBSOCKET: Aggiorna tutti i client connessi
        socketio.emit('mempool_update', len(mempool))
        broadcast('/gossip', data)
    return "OK", 200

@app.route('/block', methods=['POST'])
def handle_block():
    data = request.json
    new_block = Block(**data)
    if not blockchain or (new_block.index == len(blockchain) and new_block.previous_hash == blockchain[-1].hash):
        if new_block.hash.startswith('0000'):
            blockchain.append(new_block)
            # Svuota mempool dai messaggi inclusi nel blocco
            global mempool
            mined_ids = [tx['id'] for tx in new_block.transactions]
            mempool = [m for m in mempool if m['id'] not in mined_ids]
            
            # AGGIORNAMENTO UI
            socketio.emit('mempool_update', len(mempool))
            socketio.emit('blockchain_update', len(blockchain))
            socketio.emit('new_block_event', vars(new_block))
            
            broadcast('/block', vars(new_block))
    return "OK", 200

@app.route('/heartbeat_recv', methods=['POST'])
def heartbeat_recv():
    data = request.json
    node_id = data['node']
    last_hash = data.get('last_hash', "N/A")
    
    # Memorizziamo l'ultimo hash dichiarato da questo peer
    peer_hashes[node_id] = last_hash
    
    # Calcoliamo le statistiche di consenso
    total_nodes = len(peer_hashes) + 1 # Peer + Me stesso
    all_hashes = list(peer_hashes.values()) + [blockchain[-1].hash if blockchain else "0"]
    
    # Troviamo l'hash più comune (il consenso)
    from collections import Counter
    hash_counts = Counter(all_hashes)
    most_common_hash, count = hash_counts.most_common(1)[0]
    
    consensus_percentage = (count / total_nodes) * 100
    
    # Inviamo il dato aggiornato alla dashboard
    socketio.emit('consensus_update', {
        'percentage': consensus_percentage,
        'hash': most_common_hash,
        'nodes_online': total_nodes
    })
    return "OK", 200

def send_heartbeat_to_peer(peer_url, data):
    """Esegue la richiesta in un thread separato per non bloccare il loop"""
    try:
        # Aumentiamo leggermente il timeout di connessione (connect), 
        # ma manteniamo basso quello di lettura (read)
        requests.post(f"{peer_url}/heartbeat_recv", json=data, timeout=(0.5, 1.5))
    except requests.exceptions.RequestException:
        # Ignoriamo silenziosamente i timeout dei peer (normale in P2P)
        pass

def heartbeat():
    while True:
        my_status = {
            "node": MY_HOSTNAME,
            "last_hash": blockchain[-1].hash if blockchain else "0",
            "height": len(blockchain)
        }
        
        # Aggiorna UI locale
        handle_heartbeat_internal(my_status)
        
        # Invia ai peer in modo ASINCRONO
        for p_url in list(peers):
            # Creiamo un micro-thread per ogni peer
            threading.Thread(target=send_heartbeat_to_peer, args=(p_url, my_status), daemon=True).start()
        
        # Usa socketio.sleep invece di time.sleep per compatibilità con eventlet
        socketio.sleep(5)

def handle_heartbeat_internal(data):
    """Logica comune per processare i dati heartbeat e inviarli via WebSocket"""
    node_id = data['node']
    peer_hashes[node_id] = data['last_hash']
    
    # Calcolo Consenso
    all_nodes_hashes = list(peer_hashes.values())
    if not all_nodes_hashes: return

    total_nodes = len(all_nodes_hashes)
    from collections import Counter
    counts = Counter(all_nodes_hashes)
    most_common_hash, count = counts.most_common(1)[0]
    
    consensus_data = {
        'percentage': (count / total_nodes) * 100,
        'hash': most_common_hash,
        'nodes_online': total_nodes
    }
    socketio.emit('consensus_update', consensus_data)

# --- MINING LOOP ---
def mining_loop():
    while True:
        if len(mempool) >= 2:
            prev_hash = blockchain[-1].hash if blockchain else "0"
            b = Block(len(blockchain), list(mempool[:2]), prev_hash)
            while not b.hash.startswith('0000'):
                b.nonce += 1
                b.hash = b.calculate_hash()
            requests.post(f"{MY_URL}/block", json=vars(b))
            print(f"{MY_URL}/block")
        time.sleep(2)

# --- DASHBOARD HTML ---
HTML_DASH = """
<!DOCTYPE html>
<html>
<head>
    <title>P2P Mesh Node</title>
    <script src="https://cdn.socket.io/4.7.2/socket.io.min.js"></script>
    <style>
        body { font-family: 'Segoe UI', Tahoma, sans-serif; background: #0f0f0f; color: #00ff00; padding: 40px; }
        .stats-container { display: flex; gap: 20px; margin-bottom: 20px; }
        .stat-card { background: #1a1a1a; border: 2px solid #333; padding: 20px; border-radius: 8px; flex: 1; text-align: center; }
        .stat-value { font-size: 2.5em; font-weight: bold; color: #fff; display: block; }
        #log { background: #000; border: 1px solid #333; height: 200px; overflow-y: auto; padding: 10px; font-family: monospace; border-radius: 8px; }
        input { background: #111; border: 1px solid #00ff00; color: #00ff00; padding: 15px; width: 80%; border-radius: 4px; }
        button { background: #00ff00; color: #000; border: none; padding: 15px 30px; font-weight: bold; cursor: pointer; border-radius: 4px; }
        button:hover { background: #00cc00; }
        .tx-msg { border-bottom: 1px solid #222; padding: 5px; color: #888; }
    </style>
</head>
<body>
    <h1>🛰️ P2P MESH NODE: {{ name }}</h1>
    
    <div class="stats-container">
        <div class="stat-card">
            <span class="stat-value" id="mem-val">0</span>
            MEMPOOL (In attesa)
        </div>
        <div class="stat-card">
            <span class="stat-value" id="bc-val">0</span>
            BLOCKCHAIN (Altezza)
        </div>
    </div>

    <div id="log"></div>

    <div style="margin-top: 30px;">
        <input id="in" placeholder="Scrivi un messaggio gossip...">
        <button onclick="send()">INVIA</button>
    </div>

    <div class="card" style="margin-bottom: 20px;">
        <div style="display: flex; justify-content: space-between; margin-bottom: 5px;">
            <span>Consenso della Rete</span>
            <span id="consensus-text">In attesa di dati...</span>
        </div>
        <div style="background: #333; height: 20px; border-radius: 10px; overflow: hidden;">
            <div id="consensus-bar" style="width: 0%; height: 100%; background: #00ff00; transition: width 0.5s, background 0.5s;"></div>
        </div>
        <small id="consensus-hash" style="color: #666; font-size: 0.7em; word-break: break-all;"></small>
    </div>

    <script>
        var socket = io();

        socket.on('mempool_update', function(count) {
            document.getElementById('mem-val').innerText = count;
        });

        socket.on('blockchain_update', function(count) {
            document.getElementById('bc-val').innerText = count;
        });

        socket.on('new_block_event', function(block) {
            const log = document.getElementById('log');
            log.innerHTML = `<div style="color: #fff;">📦 Blocco #${block.index} minato! Hash: ${block.hash.substring(0,16)}...</div>` + log.innerHTML;
        });

        socket.on('consensus_update', function(data) {
            console.log("Dati consenso ricevuti:", data);
            const bar = document.getElementById('consensus-bar');
            const text = document.getElementById('consensus-text');
            const hash = document.getElementById('consensus-hash');
            
            const percent = Math.round(data.percentage);
            bar.style.width = percent + '%';
            text.innerText = `${percent}% (${data.nodes_online} nodi rilevati)`;
            hash.innerText = `Hash di Consenso: ${data.hash}`;
            
            // Cambia colore in base al consenso
            if (percent < 51) {
                bar.style.background = '#ff4444'; // Pericolo: Nessun consenso chiaro
            } else if (percent < 100) {
                bar.style.background = '#ffbb33'; // Attenzione: Alcuni nodi sono fuori sincro
            } else {
                bar.style.background = '#00ff00'; // Ottimo: Tutti i nodi sono d'accordo
            }
        });

        socket.on('connect', () => console.log("Connesso al WebSocket del nodo!"));

        function send() {
            const el = document.getElementById('in');
            fetch('/inject', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({text: el.value})
            });
            el.value = '';
        }
    </script>
</body>
</html>
"""

@app.route('/')
def index():
    return render_template_string(HTML_DASH, name=MY_HOSTNAME)

if __name__ == '__main__':
    print(" [SISTEMA] Avvio nodo in corso...")
    
    # Thread Discovery
    t1 = threading.Thread(target=discover_peers, daemon=True)
    t1.start()
    print(" [SISTEMA] Thread Discovery lanciato.")

    # Thread Mining
    t2 = threading.Thread(target=mining_loop, daemon=True)
    t2.start()
    print(" [SISTEMA] Thread Mining lanciato.")

    socketio.start_background_task(heartbeat)
    print(" [SISTEMA] Thread Heartbeat lanciato.")

    # Avvio Server
    print(f" [SISTEMA] Server in ascolto su {MY_URL}", flush=True)
    socketio.run(app, host='0.0.0.0', port=5000, allow_unsafe_werkzeug=True)
