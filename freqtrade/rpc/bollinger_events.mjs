// Small stdin adapter. Signal definitions live exclusively in the chart module.
import { readFileSync } from 'node:fs';
import { bollingerStudy } from './api_server/ui/swing-alerts/signals.js';

const { candles, seconds, through } = JSON.parse(readFileSync(0, 'utf8'));
const bars = candles.map(([time, open, high, low, close, volume]) =>
  ({ time, open, high, low, close, volume }));
const { live, alerts } = bollingerStudy(bars, through, seconds);
process.stdout.write(JSON.stringify([
  ...alerts.filter(s => s.closed_at === through),
  ...live.filter(s => s.time === through),
]));
