FROM europe-west2-docker.pkg.dev/secret-compass-181513/spotify-repo/spotify-base:latest

WORKDIR /app

# Ensure unbuffered logging in Cloud Run
ENV PYTHONUNBUFFERED=1

# Install application requirements on top of the pre-built base image
# (torch / sentence-transformers / pandas / numpy are already satisfied there)
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy pipeline scripts
COPY *.py ./

CMD ["python", "sync.py"]
