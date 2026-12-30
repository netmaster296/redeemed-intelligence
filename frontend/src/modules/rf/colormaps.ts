export type ColormapName = 'inferno' | 'amber' | 'turbo' | 'viridis' | 'radar' | 'arctic';

export interface ColormapMeta {
  id: ColormapName;
  label: string;
  description: string;
}

export const COLORMAP_LIST: readonly ColormapMeta[] = [
  { id: 'inferno', label: 'Inferno', description: 'Perceptually uniform obsidian-crimson-gold' },
  { id: 'amber', label: 'Gold Phosphor', description: 'Editorial dark charcoal to burnished gold & ivory' },
  { id: 'turbo', label: 'Turbo', description: 'High-contrast full spectral rainbow' },
  { id: 'viridis', label: 'Viridis', description: 'Perceptually uniform indigo-teal-yellow' },
  { id: 'radar', label: 'Radar', description: 'Tactical SIGINT forest phosphor green' },
  { id: 'arctic', label: 'Arctic', description: 'Charcoal-to-ice-cyan cold contrast' },
] as const;

type ColorStop = readonly [number, number, number, number]; // [t in 0..1, r, g, b]

const COLORMAP_STOPS: Record<ColormapName, readonly ColorStop[]> = {
  // Perceptually uniform Matplotlib Inferno anchored to GuerrillaCite dark desk
  inferno: [
    [0.0, 12, 14, 18],
    [0.12, 30, 15, 62],
    [0.25, 76, 16, 102],
    [0.38, 122, 32, 104],
    [0.5, 166, 49, 92],
    [0.62, 206, 74, 68],
    [0.74, 234, 118, 42],
    [0.85, 242, 174, 48],
    [0.94, 247, 214, 96],
    [1.0, 252, 250, 208],
  ],
  // GuerrillaCite Signature Gold / Amber Phosphor palette (#111317 -> #e0a82e -> #f2be42 -> #edeae1)
  amber: [
    [0.0, 15, 17, 21],
    [0.14, 34, 27, 22],
    [0.28, 66, 46, 23],
    [0.44, 108, 72, 24],
    [0.6, 158, 108, 29],
    [0.75, 214, 154, 42],
    [0.87, 242, 190, 66],
    [0.95, 247, 221, 142],
    [1.0, 250, 245, 232],
  ],
  // Adapted Google Turbo anchored to dark charcoal floor with vivid peak
  turbo: [
    [0.0, 12, 14, 20],
    [0.08, 24, 39, 94],
    [0.18, 44, 88, 182],
    [0.3, 38, 146, 210],
    [0.42, 34, 194, 174],
    [0.54, 92, 226, 116],
    [0.66, 182, 236, 62],
    [0.77, 244, 194, 52],
    [0.87, 244, 116, 44],
    [0.95, 228, 64, 58],
    [1.0, 252, 236, 218],
  ],
  // Matplotlib Viridis anchored to dark desk
  viridis: [
    [0.0, 14, 14, 22],
    [0.1, 68, 1, 84],
    [0.22, 72, 40, 120],
    [0.35, 62, 73, 137],
    [0.48, 49, 104, 142],
    [0.6, 38, 130, 142],
    [0.72, 31, 158, 137],
    [0.82, 53, 183, 121],
    [0.91, 110, 206, 88],
    [0.96, 181, 222, 43],
    [1.0, 253, 231, 37],
  ],
  // Tactical forest-emerald radar phosphor (#111317 -> #152b1f -> #5dc98a -> #f2be42)
  radar: [
    [0.0, 13, 16, 18],
    [0.14, 16, 34, 26],
    [0.28, 21, 60, 44],
    [0.44, 30, 96, 67],
    [0.6, 48, 144, 98],
    [0.75, 93, 201, 138],
    [0.87, 152, 230, 166],
    [0.95, 224, 238, 138],
    [1.0, 250, 245, 210],
  ],
  // Charcoal-to-ice-cyan palette
  arctic: [
    [0.0, 13, 16, 22],
    [0.15, 18, 32, 52],
    [0.3, 24, 56, 94],
    [0.45, 30, 92, 142],
    [0.6, 40, 136, 186],
    [0.74, 62, 186, 218],
    [0.86, 116, 220, 240],
    [0.94, 186, 238, 248],
    [1.0, 244, 250, 252],
  ],
};

function buildLut(stops: readonly ColorStop[]): Uint8ClampedArray {
  const lut = new Uint8ClampedArray(256 * 4);
  for (let i = 0; i < 256; i++) {
    const t = i / 255;
    let s0 = stops[0];
    let s1 = stops[stops.length - 1];
    for (let j = 0; j < stops.length - 1; j++) {
      if (t >= stops[j][0] && t <= stops[j + 1][0]) {
        s0 = stops[j];
        s1 = stops[j + 1];
        break;
      }
    }
    const span = s1[0] - s0[0];
    const f = span > 0 ? (t - s0[0]) / span : 0;
    const base = i * 4;
    lut[base] = Math.round(s0[1] + (s1[1] - s0[1]) * f);
    lut[base + 1] = Math.round(s0[2] + (s1[2] - s0[2]) * f);
    lut[base + 2] = Math.round(s0[3] + (s1[3] - s0[3]) * f);
    lut[base + 3] = 255;
  }
  return lut;
}

export const COLORMAP_LUTS: Record<ColormapName, Uint8ClampedArray> = {
  inferno: buildLut(COLORMAP_STOPS.inferno),
  amber: buildLut(COLORMAP_STOPS.amber),
  turbo: buildLut(COLORMAP_STOPS.turbo),
  viridis: buildLut(COLORMAP_STOPS.viridis),
  radar: buildLut(COLORMAP_STOPS.radar),
  arctic: buildLut(COLORMAP_STOPS.arctic),
};

export function getColormapLut(name: ColormapName): Uint8ClampedArray {
  return COLORMAP_LUTS[name] ?? COLORMAP_LUTS.inferno;
}

export function getColormapGradientCss(
  name: ColormapName,
  direction: 'to right' | 'to top' | 'to bottom' = 'to right',
): string {
  const stops = COLORMAP_STOPS[name] ?? COLORMAP_STOPS.inferno;
  const parts = stops.map(
    ([t, r, g, b]) => `rgb(${r}, ${g}, ${b}) ${Math.round(t * 100)}%`,
  );
  return `linear-gradient(${direction}, ${parts.join(', ')})`;
}
