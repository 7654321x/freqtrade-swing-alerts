# FreqUI chart controls patch

The installed interface is FreqUI 3.1.3 (`freqtrade/rpc/api_server/ui/installed/.uiversion`). The source changes are kept as a patch against the matching upstream tag so they can be reviewed and rebuilt without editing minified assets.

Upstream source: https://github.com/freqtrade/frequi/tree/3.1.3

To rebuild after changing the patch:

1. Clone the `3.1.3` tag of `freqtrade/frequi`.
2. From that checkout, run `git apply <path-to-this-patch>`.
3. Run `pnpm install --frozen-lockfile` and `pnpm build`.
4. Copy the contents of `dist` into `freqtrade/rpc/api_server/ui/installed`.
5. Set `freqtrade/rpc/api_server/ui/installed/.uiversion` to `3.1.3-local`.

The toolbar exposes `1m`, `5m`, `15m`, `1h`, `4h`, and `1d`; `1s` is excluded because Binance futures OHLCV does not provide one-second candles. The active strategy timeframe continues to use Freqtrade's analyzed candle endpoint. Other selected intervals use the chart-only endpoint and include the current, incomplete candle. The 1m chart refreshes every 5 seconds; other chart-only intervals refresh every 30 seconds.
