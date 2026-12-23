FROM node:22-bookworm-slim AS node
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=node /usr/local/bin/node /usr/local/bin/node
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 libgomp1 libatomic1 \
    && rm -rf /var/lib/apt/lists/* && node --version \
    && useradd --uid 1000 --create-home swing && mkdir user_data && chown swing:swing user_data
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY freqtrade/ ./freqtrade/
COPY swing_viewer.py ./
COPY scripts/run_alert_notifier.py scripts/start_paper_bot.sh ./scripts/
COPY scripts/check_swing_alerts.py scripts/check_swing_top_short.py ./scripts/
COPY scripts/swing_study/ ./scripts/swing_study/
USER swing
RUN python -c "import swing_viewer, freqtrade.rpc.alert_notifier, freqtrade.rpc.quant_overlay" \
    && node --input-type=module -e "import './freqtrade/rpc/api_server/ui/swing-alerts/signals.js'"
CMD ["python", "swing_viewer.py", "--no-browser"]
