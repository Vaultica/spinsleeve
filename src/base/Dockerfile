FROM python:3.11-slim

WORKDIR /app

# Ensure unbuffered logging in Cloud Run
ENV PYTHONUNBUFFERED=1

# Install CPU-only PyTorch first so sentence-transformers does not pull the
# multi-GB CUDA wheel set
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu

# Install shared heavy dependencies (cached into this base image)
COPY requirements-base.txt ./
RUN pip install --no-cache-dir -r requirements-base.txt

# Pre-cache the MiniLM model into a Docker layer (DEBT-03)
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2')"
