import { z } from 'zod';

export const ModsSchema = z
  .object({
    shift: z.boolean().optional(),
    ctrl: z.boolean().optional(),
    alt: z.boolean().optional(),
    cmd: z.boolean().optional(),
  })
  .partial();

export const EventSchema = z.object({
  t: z.number(),
  x: z.number(),
  y: z.number(),
  grid: z.tuple([z.number(), z.number()]),
  type: z.string(),
  mods: ModsSchema.optional(),
});

export const HeaderSchema = z.object({
  width: z.number(),
  height: z.number(),
  grid: z.tuple([z.number(), z.number()]),
  scale: z.number().optional(),
  timestamp: z.number().optional(),
});

export const MetadataSchema = z
  .object({
    source: z.string().optional(),
    version: z.string().optional(),
  })
  .passthrough();

export const MausSchema = z.object({
  header: HeaderSchema,
  events: z.array(EventSchema),
  metadata: MetadataSchema.optional(),
});

export type Maus = z.infer<typeof MausSchema>;
export type MausEvent = z.infer<typeof EventSchema>;
export type MausHeader = z.infer<typeof HeaderSchema>;
