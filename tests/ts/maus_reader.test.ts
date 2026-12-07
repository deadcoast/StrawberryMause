import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { readMausFile, summarizeMaus } from '../../ts/maus/reader.js';
import { MausSchema, eventsChecksum } from '../../ts/maus/schema.js';
import canonicalize from 'canonicalize';

const fixture = JSON.parse(readFileSync('examples/minimal.maus.json', 'utf8'));
const invalidCases: {name: string; path: (string | number)[]; value: unknown}[] =
  JSON.parse(readFileSync('tests/fixtures/session-invalid.json', 'utf8'));

describe('canonical .maus interchange', () => {
  it('accepts Python checksum across exponent, negative zero, Unicode and safe integer', async () => {
    const signed = await readMausFile('tests/fixtures/session-checksum.json');
    expect(signed.header.checksum).toBe(
      'sha256:36f1cd919cf3517b0ef80e24fcf29b21b915d483e95490df4fbb419ab9306718');
    expect(eventsChecksum(signed.events)).toBe(signed.header.checksum);
    expect(canonicalize(signed.events)).toBe(
      '[{"action":{"button":"left","modifiers":["ctrl"],"type":"drag"},' +
      '"grid":{"x":1e-7,"y":0},"id":"mouse-🐭","time":9007199254740991}]');
  });
  it('validates optional RFC8785 event checksums and rejects tampering', () => {
    const data = structuredClone(fixture);
    data.events = [];
    data.header.checksum =
      'sha256:4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945';
    expect(MausSchema.safeParse(data).success).toBe(true);
    data.events = fixture.events;
    expect(MausSchema.safeParse(data).success).toBe(false);
  });
  it('reads the Python-produced session and summarizes source-defined fields', async () => {
    const maus = await readMausFile('examples/minimal.maus.json');
    expect(maus.events[0].grid.x).toBe(0.5);
    expect(maus.header.origin).toEqual([0, 0]);
    expect(summarizeMaus(maus)).toEqual({
      width: 1920, height: 1080, origin: [0, 0], events: 2,
      eventTypes: {click: 1, release: 1}, timeSpan: 100, duration: 250,
      author: 'StrawberryMaus', version: '1.0',
    });
  });
  it.each(invalidCases)('rejects $name', ({path, value}) => {
    const data = structuredClone(fixture);
    let target = data;
    for (const part of path.slice(0, -1)) target = target[part];
    target[path[path.length - 1]] = value;
    expect(MausSchema.safeParse(data).success).toBe(false);
  });
  it('rejects nonfinite coordinates', () => {
    for (const x of [NaN, Infinity, -Infinity]) {
      const data = structuredClone(fixture);
      data.events[0].grid.x = x;
      expect(MausSchema.safeParse(data).success).toBe(false);
    }
  });
  it('accepts documented defaults and version spelling without coercion', () => {
    const data = structuredClone(fixture);
    data.header.version = '1.0.0';
    delete data.header.origin;
    delete data.metadata;
    delete data.events[0].action.modifiers;
    const result = MausSchema.parse(data);
    expect(result.header.origin).toEqual([0, 0]);
    expect(result.metadata.tags).toEqual([]);
    expect(result.events[0].action.modifiers).toEqual([]);
  });
});
