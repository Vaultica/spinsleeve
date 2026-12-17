FROM europe-west2-docker.pkg.dev/secret-compass-181513/spotify-repo/spotify-base:latest

WORKDIR /app

# Ensure unbuffered logging in Cloud Run
ENV PYTHONUNBUFFERED=1

# Install application requirements on top of the pre-built base image
# (torch / sentence-transformers / pandas / numpy are already satisfied there)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source and modules
COPY app_config.py .
COPY app.py .
COPY routes/ routes/
COPY services/ services/
COPY templates/ templates/
COPY pipeline_v2/ pipeline_v2/
COPY data/ data/

EXPOSE 8080

CMD exec gunicorn --bind :$PORT --workers 1 --threads 8 --timeout 0 app:app
