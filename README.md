Il progetto è una Blockchain Peer-to-Peer (P2P), costruita per essere totalmente decentralizzata. Non esiste un server centrale; ogni "nodo" (il container Docker) è contemporaneamente un client e un server.

Ecco i quattro pilastri che permettono al sistema di funzionare:

1. Architettura di Rete: "Pure P2P" con Nginx
Invece di avere un unico punto di accesso, abbiamo creato una maglia di nodi identici.

Entry Point (Nginx): Funge da "portinaio". Quando ti colleghi a http://localhost, Nginx ti smista su uno dei nodi attivi. Grazie all'istruzione ip_hash, rimani collegato allo stesso nodo per mantenere stabile la connessione WebSocket.

Auto-Discovery (DNS): I nodi non sanno inizialmente chi sono i loro vicini. Ogni nodo interroga il DNS interno di Docker (node) per ottenere la lista degli IP degli altri nodi e iniziare a scambiarsi messaggi.

2. Il Ciclo di Vita di un Messaggio (Gossip Protocol)
Quando scrivi un messaggio nella dashboard, accade questo:

Iniezione e Firma: Il nodo a cui sei collegato riceve il testo, lo firma con la sua Chiave Privata RSA e gli assegna un ID univoco.

Propagazione: Il nodo invia il pacchetto firmato a tutti i peer che conosce via HTTP POST (/gossip).

Validazione: Ogni peer che riceve il messaggio verifica la firma con la Chiave Pubblica del mittente. Se è valida e non ha mai visto quel messaggio, lo aggiunge alla sua Mempool (una sala d'attesa) e lo invia a sua volta ai suoi vicini.

3. Consenso e Mining (Proof of Work)
Per evitare che chiunque possa scrivere dati falsi nella blockchain, abbiamo introdotto la competizione:

La Sfida: Quando un nodo ha almeno 2 messaggi nella Mempool, avvia il mining_loop. Deve trovare un numero casuale (Nonce) tale che l'hash dell'intero blocco inizi con una sequenza di zeri (es. 0000).

Il Premio: Il primo nodo che risolve il puzzle "vince" il blocco e lo trasmette alla rete.

Regola della Catena più Lunga: Se un nodo riceve un blocco valido che è più avanti nella cronologia rispetto alla sua copia locale, accetta la "verità" dell'altro nodo e aggiorna la sua blockchain.

4. Monitoraggio in Tempo Reale (Heartbeat & WebSocket)
La dashboard non è statica, ma riflette la "salute" della rete:

Heartbeat: Ogni 5 secondi, ogni nodo grida: "Io sono il Nodo X e il mio ultimo blocco ha questo hash!".

Barra del Consenso: Il nodo a cui sei collegato raccoglie questi gridi. Se il 100% dei nodi dichiara lo stesso hash, la barra è verde. Se qualcuno è rimasto indietro o ha una versione diversa, la barra cala, segnalando un problema di sincronizzazione.

WebSockets: Grazie a SocketIO, il server "spinge" i dati al browser. Non è il browser a chiedere "ci sono novità?", ma è il nodo a dire "Ehi, è appena stato minato un blocco!".