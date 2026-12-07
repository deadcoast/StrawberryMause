import { z } from 'zod';
import { createHash } from 'node:crypto';
import canonicalize from 'canonicalize';

// No coercion or passthrough: unsupported extensions must be explicitly versioned.
const integer = z.number().int().safe();
const time = integer.nonnegative();
const nonempty = z.string().refine(value => value.trim().length > 0, 'Required text');
const coordinate = z.number().finite().min(0).max(1);

export const ModsSchema = z.array(z.enum(['shift', 'ctrl', 'alt', 'cmd']))
  .refine(mods => new Set(mods).size === mods.length, 'Duplicate modifier');

export const EventSchema = z.object({
  id: nonempty,
  time,
  grid: z.object({ x: coordinate, y: coordinate }).strict(),
  action: z.object({
    type: z.enum(['click', 'drag', 'release', 'move']),
    button: z.enum(['left', 'right', 'middle']),
    modifiers: ModsSchema.default([]),
  }).strict(),
}).strict();

export const HeaderSchema = z.object({
  version: z.enum(['1.0', '1.0.0']),
  created: nonempty,
  duration: time,
  resolution: z.tuple([integer.positive(), integer.positive()]),
  // Global display origin in pixels; older sessions assume the primary origin.
  origin: z.tuple([integer, integer]).default([0, 0]),
  checksum: z.string().regex(/^sha256:[0-9a-f]{64}$/).optional(),
}).strict();

export const MetadataSchema = z.object({
  tags: z.array(z.string()).default([]),
  description: z.string().default(''),
  author: z.string().default(''),
}).strict();

export const MausSchema = z.object({
  header: HeaderSchema,
  events: z.array(EventSchema),
  metadata: MetadataSchema.default({}),
}).strict().superRefine((maus, context) => {
  const ids = new Set<string>();
  let previous = 0;
  for (const [index, event] of maus.events.entries()) {
    if (ids.has(event.id)) {
      context.addIssue({code: z.ZodIssueCode.custom, path: ['events', index, 'id'],
        message: 'Duplicate event ID'});
    }
    if (event.time < previous) {
      context.addIssue({code: z.ZodIssueCode.custom, path: ['events', index, 'time'],
        message: 'Events must be ordered by time'});
    }
    previous = event.time;
    ids.add(event.id);
  }
  if (maus.header.duration < previous) {
    context.addIssue({code: z.ZodIssueCode.custom, path: ['header', 'duration'],
      message: 'Duration must cover all event times'});
  }
  if (maus.header.checksum !== undefined) {
    try {
      if (maus.header.checksum !== eventsChecksum(maus.events)) {
        context.addIssue({code: z.ZodIssueCode.custom, path: ['header', 'checksum'],
          message: 'Events checksum mismatch'});
      }
    } catch {
      context.addIssue({code: z.ZodIssueCode.custom, path: ['header', 'checksum'],
        message: 'Events cannot be canonicalized'});
    }
  }
});

/** SHA256 of RFC8785 UTF-8 bytes for validated, default-normalized events only.
 * Header/metadata are excluded. This matches domain.session.events_checksum.
 */
export function eventsChecksum(events: readonly MausEvent[]): string {
  const encoded = canonicalize(events);
  if (encoded === undefined) throw new Error('Events cannot be canonicalized');
  return 'sha256:' + createHash('sha256').update(encoded, 'utf8').digest('hex');
}

export type Maus = z.infer<typeof MausSchema>;
export type MausEvent = z.infer<typeof EventSchema>;
export type MausHeader = z.infer<typeof HeaderSchema>;
