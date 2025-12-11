import { promises as fs } from 'fs';
import { MausSchema, type Maus } from './schema';

export async function readMausFile(filePath: string): Promise<Maus> {
  const raw = await fs.readFile(filePath, 'utf-8');
  const json = JSON.parse(raw);
  return MausSchema.parse(json);
}

export function summarizeMaus(maus: Maus) {
  const totalEvents = maus.events.length;
  const typeCounts = new Map<string, number>();
  let minT = Number.POSITIVE_INFINITY;
  let maxT = Number.NEGATIVE_INFINITY;

  for (const event of maus.events) {
    typeCounts.set(event.type, (typeCounts.get(event.type) ?? 0) + 1);
    if (event.t < minT) minT = event.t;
    if (event.t > maxT) maxT = event.t;
  }

  const timeSpan = Number.isFinite(minT) && Number.isFinite(maxT) ? maxT - minT : 0;

  return {
    width: maus.header.width,
    height: maus.header.height,
    grid: maus.header.grid,
    events: totalEvents,
    eventTypes: Object.fromEntries(typeCounts),
    timeSpan,
    source: maus.metadata?.source ?? null,
    version: maus.metadata?.version ?? null,
  };
}
