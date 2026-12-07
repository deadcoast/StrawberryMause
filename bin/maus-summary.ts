#!/usr/bin/env node
import { readMausFile, summarizeMaus } from '../ts/maus/reader.js';

async function main() {
  const filePath = process.argv[2];
  if (!filePath) {
    console.error('Usage: maus-summary <file.maus.json>');
    process.exit(2);
  }

  try {
    const maus = await readMausFile(filePath);
    const summary = summarizeMaus(maus);
    console.log(JSON.stringify(summary, null, 2));
  } catch (err) {
    console.error('Failed to read .maus file:', (err as Error).message);
    process.exit(1);
  }
}

main();
