# OPTIONAL container image for CIA. Docker is NOT required: CIA runs natively on Windows (install.bat).
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 CIA_HOME=/cia
WORKDIR /cia
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY pyproject.toml README.md ./
COPY cia ./cia
COPY config ./config
RUN pip install --no-cache-dir --no-deps . && useradd --create-home --uid 10001 cia && mkdir -p /cia/data /cia/reports /cia/logs /input \
    && chown -R cia:cia /cia
USER cia
# Inside the container the server must listen on all interfaces; docker-compose publishes it on 127.0.0.1 only.
ENV CIA_SERVER__HOST=0.0.0.0 CIA_SERVER__ALLOW_REMOTE=true
EXPOSE 8000
CMD ["cia", "serve"]
