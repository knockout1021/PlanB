FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
# Fixed stake per trade. A STAKE variable in Railway overrides this.
ENV STAKE=1
# Markets to trade. A SYMBOLS variable in Railway overrides this.
ENV SYMBOLS=cryBTCUSD,cryETHUSD
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py .
CMD ["python", "bot.py"]
