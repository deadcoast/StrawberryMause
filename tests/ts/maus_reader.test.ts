import { promises as fs } from 'fs';
import { describe, expect, it } from 'vitest';
import { readMausFile, summarizeMaus } from '../../ts/maus/reader';

describe('TS .maus reader', () => {
  it('reads and validates a .maus file (examples)', async () => {
    // Ensure example exists; Python Makefile target produces this
    const path = 'examples/out.maus.json';
    const stat = await fs.stat(path);
    expect(stat.isFile()).toBe(true);

    const maus = await readMausFile(path);
    expect(maus.header.width).toBeGreaterThan(0);
    expect(maus.header.height).toBeGreaterThan(0);
    expect(Array.isArray(maus.events)).toBe(true);

    const summary = summarizeMaus(maus);
    expect(summary.events).toBe(maus.events.length);
    expect(summary.grid.length).toBe(2);
  });
});
