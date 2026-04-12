FROM python:3.11-slim

LABEL org.opencontainers.image.source="https://github.com/lobster-republic/lobster-werewolf"
LABEL org.opencontainers.image.description="Lobster Werewolf HTTP server - LLM multi-agent werewolf game"
LABEL org.opencontainers.image.licenses="MIT-0"

WORKDIR /app

# 只需要 Python 标准库 —— 无 pip 依赖
COPY werewolf_server.py agent.py game.py personalities.py llm_client.py ./

ENV PORT=8080
ENV BIND=0.0.0.0
ENV PYTHONUNBUFFERED=1

EXPOSE 8080

# 健康检查：探测 /health
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD python3 -c "import urllib.request,sys; r=urllib.request.urlopen('http://127.0.0.1:'+__import__('os').environ.get('PORT','8080')+'/health',timeout=2); sys.exit(0 if r.status==200 else 1)"

CMD ["python3", "werewolf_server.py"]
