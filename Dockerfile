FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# One process, four threads: the login limiter keeps its counts in process memory,
# so with two workers each visitor effectively got twice the allowance and the
# count depended on which worker answered. DB connections are per request.
CMD ["gunicorn","app:app","--bind","0.0.0.0:8000","--workers","1","--threads","4","--timeout","120"]
