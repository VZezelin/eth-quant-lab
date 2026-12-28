FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --uid 10001 lab
COPY ethlab ethlab
# Checkouts can be owner-only. Keep source root-owned and readable by lab.
RUN chmod -R a+rX ethlab
USER lab
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=45s CMD python -c "import os,urllib.request; urllib.request.urlopen('http://localhost:'+os.getenv('PORT','8080')+'/health',timeout=3)"
CMD ["python","-m","ethlab.worker"]
