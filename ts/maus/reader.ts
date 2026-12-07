import { promises as fs } from 'node:fs';
import { MausSchema, type Maus } from './schema.js';

export async function readMausFile(filePath: string): Promise<Maus> {
  const raw = await fs.readFile(filePath, 'utf-8');
  return MausSchema.parse(JSON.parse(raw));
}

/** Resolution and origin are pixels; duration and event timeSpan are milliseconds.
 * timeSpan excludes leading/trailing idle time; duration is the full session length.
 */
export function summarizeMaus(maus: Maus) {
  const typeCounts = new Map<string, number>();
  for (const event of maus.events) {
    const type = event.action.type;
    typeCounts.set(type, (typeCounts.get(type) ?? 0) + 1);
  }
  const events = maus.events;
  return {
    width: maus.header.resolution[0],
    height: maus.header.resolution[1],
    origin: maus.header.origin,
    events: events.length,
    eventTypes: Object.fromEntries(typeCounts),
    timeSpan: events.length ? events[events.length - 1].time - events[0].time : 0,
    duration: maus.header.duration,
    author: maus.metadata.author,
    version: maus.header.version,
  };
}
