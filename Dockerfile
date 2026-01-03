# Usa un'immagine Python leggera
FROM python:3.9-slim
ENV PYTHONUNBUFFERED=1

# Imposta la directory di lavoro
WORKDIR /app

# Copia i requisiti e installa Flask e Requests
# In alternativa: RUN pip install flask requests
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copia lo script del nodo
COPY node.py .

# Espone la porta interna del container
EXPOSE 5000

# Avvia lo script
CMD ["python", "node.py"]
