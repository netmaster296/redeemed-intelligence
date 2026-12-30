import * as THREE from 'three';
import maplibregl, {
  type CustomLayerInterface,
  type CustomRenderMethodInput,
  type Map as MapLibreMap,
} from 'maplibre-gl';
import type { GeoJSONFeatureCollection } from '../../types/rf';

type AircraftVariant = 'airliner' | 'fighter' | 'heavy_mil' | 'awacs' | 'helicopter' | 'ga';
type VesselVariant = 'cargo' | 'tanker' | 'passenger' | 'military' | 'small';

interface PoolEntry {
  group: THREE.Group;
  variant: string;
  rotor?: THREE.Object3D;
  wake?: THREE.Object3D;
  lastSeenFrame: number;
}

const FIGHTER_TYPES = new Set([
  'F16', 'F15', 'F18', 'FA18', 'F18S', 'F22', 'F35', 'T38', 'T6', 'TEX2',
  'EUFI', 'RFAL', 'GRPN', 'SU27', 'SU30', 'SU34', 'SU35', 'MIG29', 'MIG31',
  'A10', 'F5', 'M200', 'TOR', 'TORN', 'HAWK', 'M346', 'L39', 'AT38', 'F14',
]);

const AWACS_TYPES = new Set([
  'E3CF', 'E3TF', 'E3', 'E2', 'E2C', 'E2D', 'P8', 'P8A', 'E7', 'E737', 'A50', 'KJ500',
]);

const HEAVY_MIL_TYPES = new Set([
  'C17', 'C130', 'C30J', 'C5', 'C5M', 'KC10', 'K35R', 'K35E', 'KC46', 'KC30',
  'A400', 'B52', 'B1', 'B2', 'R135', 'E6', 'E8', 'P3', 'C2', 'C27J', 'C295',
  'IL76', 'AN12', 'AN26', 'AN124', 'Y20', 'A332', 'A330', 'B762', 'C40',
]);

const HELI_TYPES = new Set([
  'H60', 'UH60', 'MH60', 'S70', 'H47', 'CH47', 'H53', 'H64', 'AH64', 'V22',
  'EC35', 'EC45', 'EC55', 'AS32', 'AS50', 'A139', 'AW139', 'B06', 'B407',
  'B412', 'B429', 'R44', 'R66', 'S76', 'S92', 'MI8', 'MI24', 'NH90', 'UH1',
]);

const GA_TYPES = new Set([
  'C172', 'C182', 'C152', 'C208', 'PA28', 'PA32', 'PA46', 'SR20', 'SR22',
  'BE20', 'BE35', 'BE36', 'BE9L', 'PC12', 'TBM7', 'TBM8', 'TBM9', 'DA40',
  'DA42', 'DA62', 'C25A', 'C25B', 'C56X', 'C680', 'CL35', 'CL60', 'GLF4',
  'GLF5', 'GLF6', 'GLEX', 'LJ45', 'LJ60', 'E55P', 'HDJT', 'SF50',
]);

const MAX_3D_ENTITIES = 160;
const MIN_3D_ZOOM = 10.5;

function classifyAircraft(props: Record<string, unknown>): AircraftVariant {
  const t = String(props.aircraft_type ?? '').trim().toUpperCase();
  const cat = String(props.category ?? '').trim().toUpperCase();
  const isMil = Boolean(props.is_military);
  const desc = String(props.desc ?? '').toLowerCase();

  if (cat === 'A7' || HELI_TYPES.has(t) || desc.includes('heli') || desc.includes('black hawk') || desc.includes('chinook') || desc.includes('apache') || desc.includes('osprey')) {
    return 'helicopter';
  }
  if (AWACS_TYPES.has(t) || desc.includes('awacs') || desc.includes('sentry') || desc.includes('hawkeye') || desc.includes('poseidon')) {
    return 'awacs';
  }
  if (FIGHTER_TYPES.has(t) || desc.includes('falcon') || desc.includes('eagle') || desc.includes('raptor') || desc.includes('lightning') || desc.includes('typhoon') || desc.includes('hornet')) {
    return 'fighter';
  }
  if (HEAVY_MIL_TYPES.has(t) || (isMil && (cat === 'A5' || cat === 'A4' || desc.includes('tanker') || desc.includes('hercules') || desc.includes('globemaster') || desc.includes('stratotanker')))) {
    return 'heavy_mil';
  }
  if (cat === 'A1' || cat === 'A2' || GA_TYPES.has(t)) {
    return 'ga';
  }
  if (isMil && t.startsWith('F')) {
    return 'fighter';
  }
  return 'airliner';
}

function classifyVessel(props: Record<string, unknown>): VesselVariant {
  const cat = String(props.ship_category ?? '').trim().toLowerCase();
  const code = Number(props.ship_type_code ?? 0);
  const label = String(props.ship_type ?? '').toLowerCase();

  if (cat === 'military' || code === 35 || code === 55 || label.includes('military') || label.includes('coast guard') || label.includes('navy')) {
    return 'military';
  }
  if (cat === 'tanker' || (code >= 80 && code <= 89) || label.includes('tanker')) {
    return 'tanker';
  }
  if (cat === 'passenger' || (code >= 60 && code <= 69) || (code >= 40 && code <= 49) || label.includes('passenger') || label.includes('ferry') || label.includes('cruise')) {
    return 'passenger';
  }
  if (cat === 'cargo' || (code >= 70 && code <= 79) || label.includes('cargo') || label.includes('container')) {
    return 'cargo';
  }
  return 'small';
}

/**
 * Shared procedural geometry & material library.
 * Local right-handed meter convention:
 *   +X = Starboard (right wing / starboard hull)
 *   +Y = Forward (nose / bow)
 *   +Z = Up (vertical stabilizer / superstructure mast)
 */
class ProceduralMeshFactory {
  private geometries: THREE.BufferGeometry[] = [];
  private materials: THREE.Material[] = [];

  private matIvory: THREE.MeshLambertMaterial;
  private matSilver: THREE.MeshLambertMaterial;
  private matGold: THREE.MeshLambertMaterial;
  private matCrimson: THREE.MeshLambertMaterial;
  private matStealth: THREE.MeshLambertMaterial;
  private matMilOlive: THREE.MeshLambertMaterial;
  private matDarkMetal: THREE.MeshLambertMaterial;
  private matCanopy: THREE.MeshLambertMaterial;
  private matHullDark: THREE.MeshLambertMaterial;
  private matHullRed: THREE.MeshLambertMaterial;
  private matDeck: THREE.MeshLambertMaterial;
  private matNavalGrey: THREE.MeshLambertMaterial;
  private matContainerRed: THREE.MeshLambertMaterial;
  private matContainerTeal: THREE.MeshLambertMaterial;
  private matContainerGold: THREE.MeshLambertMaterial;
  private matRotor: THREE.MeshBasicMaterial;
  private matWake: THREE.MeshBasicMaterial;

  // Shared geometries
  private boxUnit: THREE.BoxGeometry;
  private cylUnit: THREE.CylinderGeometry;
  private coneUnit: THREE.ConeGeometry;
  private discUnit: THREE.CylinderGeometry;
  private wakeGeo: THREE.BufferGeometry;

  constructor() {
    const mkLambert = (color: number, emissive = 0x000000) => {
      const m = new THREE.MeshLambertMaterial({
        color,
        emissive,
        side: THREE.DoubleSide,
      });
      this.materials.push(m);
      return m;
    };

    this.matIvory = mkLambert(0xf1eee6, 0x161614);
    this.matSilver = mkLambert(0xcbd5e1, 0x101318);
    this.matGold = mkLambert(0xf2be42, 0x3b2c08);
    this.matCrimson = mkLambert(0xf06e67, 0x331210);
    this.matStealth = mkLambert(0x3a4250, 0x0b0d12);
    this.matMilOlive = mkLambert(0x6b747e, 0x12151a);
    this.matDarkMetal = mkLambert(0x232833, 0x050608);
    this.matCanopy = mkLambert(0xf59e0b, 0x452b04);
    this.matHullDark = mkLambert(0x202938, 0x06080c);
    this.matHullRed = mkLambert(0x8c2d2d, 0x1d0909);
    this.matDeck = mkLambert(0x475569, 0x0b0e14);
    this.matNavalGrey = mkLambert(0x64748b, 0x10151d);
    this.matContainerRed = mkLambert(0xc2413b, 0x1f0a09);
    this.matContainerTeal = mkLambert(0x1f8a96, 0x062024);
    this.matContainerGold = mkLambert(0xd9a12b, 0x291e06);

    this.matRotor = new THREE.MeshBasicMaterial({
      color: 0xe2e8f0,
      transparent: true,
      opacity: 0.34,
      side: THREE.DoubleSide,
      depthWrite: false,
    });
    this.matWake = new THREE.MeshBasicMaterial({
      color: 0xe2f3ff,
      transparent: true,
      opacity: 0.32,
      side: THREE.DoubleSide,
      depthWrite: false,
    });
    this.materials.push(this.matRotor, this.matWake);

    this.boxUnit = new THREE.BoxGeometry(1, 1, 1);
    this.cylUnit = new THREE.CylinderGeometry(0.5, 0.5, 1, 10);
    this.coneUnit = new THREE.ConeGeometry(0.5, 1, 10);
    this.discUnit = new THREE.CylinderGeometry(0.5, 0.5, 1, 18);

    // V-wake plane extending astern (-Y) on Z=0
    const wakeShape = new THREE.BufferGeometry();
    const wakeVerts = new Float32Array([
      -0.35, 0, 0,
      0.35, 0, 0,
      -1.8, -1, 0,
      0.35, 0, 0,
      1.8, -1, 0,
      -1.8, -1, 0,
    ]);
    wakeShape.setAttribute('position', new THREE.BufferAttribute(wakeVerts, 3));
    wakeShape.computeVertexNormals();
    this.wakeGeo = wakeShape;

    this.geometries.push(
      this.boxUnit,
      this.cylUnit,
      this.coneUnit,
      this.discUnit,
      this.wakeGeo,
    );
  }

  private addPart(
    parent: THREE.Object3D,
    geo: THREE.BufferGeometry,
    mat: THREE.Material,
    pos: [number, number, number],
    scale: [number, number, number],
    rot?: [number, number, number],
  ): THREE.Mesh {
    const mesh = new THREE.Mesh(geo, mat);
    mesh.position.set(pos[0], pos[1], pos[2]);
    mesh.scale.set(scale[0], scale[1], scale[2]);
    if (rot) mesh.rotation.set(rot[0], rot[1], rot[2]);
    parent.add(mesh);
    return mesh;
  }

  createAircraft(variant: AircraftVariant, isMilitary: boolean): { group: THREE.Group; rotor?: THREE.Object3D } {
    const g = new THREE.Group();
    const accent = isMilitary ? this.matCrimson : this.matGold;

    if (variant === 'airliner') {
      // Fuselage (~46m long, 4.4m dia)
      this.addPart(g, this.cylUnit, this.matIvory, [0, 0, 2.2], [4.4, 38, 4.4]);
      // Nose cone (+Y) & tail cone (-Y)
      this.addPart(g, this.coneUnit, this.matIvory, [0, 22, 2.2], [4.4, 6.5, 4.4]);
      this.addPart(g, this.coneUnit, this.matIvory, [0, -22, 2.3], [4.2, 6.5, 4.2], [Math.PI, 0, 0]);
      // Swept main wings (left & right)
      this.addPart(g, this.boxUnit, this.matSilver, [11.5, -1.5, 1.8], [21, 5.2, 0.7], [0, 0, -0.34]);
      this.addPart(g, this.boxUnit, this.matSilver, [-11.5, -1.5, 1.8], [21, 5.2, 0.7], [0, 0, 0.34]);
      // Twin underwing turbofans
      this.addPart(g, this.cylUnit, this.matDarkMetal, [7.8, 1.5, 0.5], [2.4, 5.4, 2.4]);
      this.addPart(g, this.cylUnit, this.matDarkMetal, [-7.8, 1.5, 0.5], [2.4, 5.4, 2.4]);
      // Tailplane & vertical stabilizer
      this.addPart(g, this.boxUnit, this.matSilver, [0, -19.5, 2.8], [15, 3.2, 0.5]);
      this.addPart(g, this.boxUnit, accent, [0, -19.0, 6.8], [0.8, 5.5, 8.2], [-0.22, 0, 0]);
      return { group: g };
    }

    if (variant === 'fighter') {
      // Sleek supersonic airframe (~18m long, ~13m span)
      this.addPart(g, this.cylUnit, this.matStealth, [0, -1, 1.6], [2.6, 14, 2.0]);
      this.addPart(g, this.coneUnit, this.matStealth, [0, 9.2, 1.6], [2.6, 6.5, 2.0]);
      // Canopy
      this.addPart(g, this.boxUnit, this.matCanopy, [0, 4.2, 2.6], [1.4, 3.6, 1.1]);
      // Swept delta wings
      this.addPart(g, this.boxUnit, this.matStealth, [4.2, -1.5, 1.4], [7.8, 5.8, 0.45], [0, 0, -0.52]);
      this.addPart(g, this.boxUnit, this.matStealth, [-4.2, -1.5, 1.4], [7.8, 5.8, 0.45], [0, 0, 0.52]);
      // Accent wingtip rails
      this.addPart(g, this.boxUnit, accent, [7.3, -3.5, 1.4], [0.45, 3.6, 0.45]);
      this.addPart(g, this.boxUnit, accent, [-7.3, -3.5, 1.4], [0.45, 3.6, 0.45]);
      // Twin canted tail fins
      this.addPart(g, this.boxUnit, this.matStealth, [1.5, -7.2, 3.2], [0.45, 3.4, 3.4], [-0.2, 0.25, 0]);
      this.addPart(g, this.boxUnit, this.matStealth, [-1.5, -7.2, 3.2], [0.45, 3.4, 3.4], [-0.2, -0.25, 0]);
      return { group: g };
    }

    if (variant === 'heavy_mil' || variant === 'awacs') {
      // Heavy transport/tanker/AWACS (~50m long, ~50m span)
      const bodyMat = this.matMilOlive;
      this.addPart(g, this.cylUnit, bodyMat, [0, 0, 3.2], [5.8, 42, 5.8]);
      this.addPart(g, this.coneUnit, bodyMat, [0, 24, 3.2], [5.8, 6.2, 5.8]);
      this.addPart(g, this.coneUnit, bodyMat, [0, -24, 3.5], [5.4, 6.2, 5.4], [Math.PI, 0, 0]);
      // High swept wings
      this.addPart(g, this.boxUnit, this.matSilver, [13.5, 0.5, 5.5], [25, 6.2, 0.9], [0, 0, -0.22]);
      this.addPart(g, this.boxUnit, this.matSilver, [-13.5, 0.5, 5.5], [25, 6.2, 0.9], [0, 0, 0.22]);
      // 4 engine pods
      for (const x of [-17, -9, 9, 17]) {
        this.addPart(g, this.cylUnit, this.matDarkMetal, [x, 2.5, 3.9], [2.2, 5.2, 2.2]);
      }
      // High T-tail
      this.addPart(g, this.boxUnit, accent, [0, -21, 9.5], [1.1, 6.4, 11.5], [-0.18, 0, 0]);
      this.addPart(g, this.boxUnit, this.matSilver, [0, -22.5, 14.5], [18, 3.8, 0.7]);
      // AWACS dorsal circular radar rotodome
      if (variant === 'awacs') {
        this.addPart(g, this.boxUnit, this.matDarkMetal, [0, -6.5, 7.6], [1.4, 3.2, 3.6]);
        this.addPart(g, this.discUnit, this.matGold, [0, -6.5, 10.2], [11.5, 1.4, 11.5], [Math.PI / 2, 0, 0]);
      }
      return { group: g };
    }

    if (variant === 'helicopter') {
      const bodyMat = isMilitary ? this.matStealth : this.matIvory;
      // Fuselage pod
      this.addPart(g, this.boxUnit, bodyMat, [0, 1.2, 2.4], [3.2, 7.8, 2.8]);
      this.addPart(g, this.boxUnit, this.matCanopy, [0, 4.4, 2.6], [2.7, 2.2, 1.8]);
      // Landing skids
      this.addPart(g, this.boxUnit, this.matDarkMetal, [1.8, 1.0, 0.3], [0.35, 6.8, 0.35]);
      this.addPart(g, this.boxUnit, this.matDarkMetal, [-1.8, 1.0, 0.3], [0.35, 6.8, 0.35]);
      // Tail boom + fin
      this.addPart(g, this.boxUnit, bodyMat, [0, -6.2, 2.6], [1.0, 8.2, 1.1]);
      this.addPart(g, this.boxUnit, accent, [0, -10.0, 3.6], [0.45, 1.8, 2.8]);
      // Animated rotor assembly
      const rotorGroup = new THREE.Group();
      rotorGroup.position.set(0, 1.0, 4.6);
      this.addPart(rotorGroup, this.discUnit, this.matRotor, [0, 0, 0], [15.5, 0.15, 15.5], [Math.PI / 2, 0, 0]);
      this.addPart(rotorGroup, this.boxUnit, this.matDarkMetal, [0, 0, 0.1], [15.4, 0.55, 0.14]);
      this.addPart(rotorGroup, this.boxUnit, this.matDarkMetal, [0, 0, 0.1], [0.55, 15.4, 0.14]);
      g.add(rotorGroup);
      return { group: g, rotor: rotorGroup };
    }

    // Light GA / Business jet (~14m)
    this.addPart(g, this.cylUnit, this.matIvory, [0, 0, 1.4], [2.0, 11.5, 2.0]);
    this.addPart(g, this.coneUnit, this.matIvory, [0, 7.2, 1.4], [2.0, 3.0, 2.0]);
    this.addPart(g, this.boxUnit, this.matSilver, [0, 0.4, 1.2], [15.0, 2.4, 0.35]);
    this.addPart(g, this.boxUnit, this.matSilver, [0, -5.2, 1.6], [5.8, 1.5, 0.28]);
    this.addPart(g, this.boxUnit, accent, [0, -5.0, 3.2], [0.4, 2.2, 3.0]);
    return { group: g };
  }

  createVessel(variant: VesselVariant): { group: THREE.Group; wake: THREE.Object3D } {
    const g = new THREE.Group();
    let wakeLength = 80;
    let wakeWidth = 14;
    let sternY = -60;

    if (variant === 'cargo') {
      // Container / Cargo ship (~185m x 28m)
      this.addPart(g, this.boxUnit, this.matHullDark, [0, -6, 4.5], [27, 148, 9]);
      this.addPart(g, this.coneUnit, this.matHullDark, [0, 82, 4.5], [27, 28, 9]);
      // Stacked colorful containers
      this.addPart(g, this.boxUnit, this.matContainerRed, [0, 38, 12], [23, 36, 7]);
      this.addPart(g, this.boxUnit, this.matContainerTeal, [0, 0, 12.5], [23, 36, 8]);
      this.addPart(g, this.boxUnit, this.matContainerGold, [0, -34, 12], [23, 28, 7]);
      // White aft bridge tower
      this.addPart(g, this.boxUnit, this.matIvory, [0, -60, 16.5], [22, 16, 17]);
      this.addPart(g, this.boxUnit, this.matGold, [0, -64, 26.5], [5.5, 6.5, 6]);
      sternY = -80;
      wakeLength = 150;
      wakeWidth = 24;
    } else if (variant === 'tanker') {
      // Broad oil/chemical tanker (~205m x 34m)
      this.addPart(g, this.boxUnit, this.matHullRed, [0, -6, 4.2], [33, 168, 8.5]);
      this.addPart(g, this.coneUnit, this.matHullRed, [0, 92, 4.2], [33, 28, 8.5]);
      this.addPart(g, this.boxUnit, this.matDeck, [0, 4, 9.0], [29, 142, 1.2]);
      // Deck pipe spine
      this.addPart(g, this.boxUnit, this.matSilver, [0, 10, 10.6], [3.5, 126, 2.0]);
      // Aft white bridge
      this.addPart(g, this.boxUnit, this.matIvory, [0, -72, 16], [26, 18, 16]);
      sternY = -90;
      wakeLength = 165;
      wakeWidth = 28;
    } else if (variant === 'passenger') {
      // White cruise / ferry (~175m x 26m)
      this.addPart(g, this.boxUnit, this.matIvory, [0, -4, 5], [25, 142, 10]);
      this.addPart(g, this.coneUnit, this.matIvory, [0, 80, 5], [25, 26, 10]);
      // Multi-deck cabin superstructure
      this.addPart(g, this.boxUnit, this.matIvory, [0, -2, 15], [22, 118, 10]);
      this.addPart(g, this.boxUnit, this.matDarkMetal, [0, 0, 15.2], [22.4, 112, 2.2]);
      this.addPart(g, this.boxUnit, this.matIvory, [0, -6, 22.5], [17, 86, 6]);
      this.addPart(g, this.boxUnit, this.matGold, [0, -28, 28.5], [6, 11, 8]);
      sternY = -75;
      wakeLength = 140;
      wakeWidth = 22;
    } else if (variant === 'military') {
      // Angular stealth naval frigate (~135m x 17m)
      this.addPart(g, this.boxUnit, this.matNavalGrey, [0, -6, 3.8], [16.5, 102, 7.6]);
      this.addPart(g, this.coneUnit, this.matNavalGrey, [0, 58, 3.8], [16.5, 26, 7.6]);
      // Superstructure & radar mast
      this.addPart(g, this.boxUnit, this.matNavalGrey, [0, 6, 11.5], [12.5, 48, 8.5]);
      this.addPart(g, this.coneUnit, this.matStealth, [0, 12, 21.5], [5.5, 12, 5.5], [Math.PI / 2, 0, 0]);
      // Aft helipad deck
      this.addPart(g, this.boxUnit, this.matDarkMetal, [0, -42, 8.0], [14.5, 24, 0.8]);
      this.addPart(g, this.discUnit, this.matGold, [0, -42, 8.6], [8.5, 0.25, 8.5], [Math.PI / 2, 0, 0]);
      sternY = -57;
      wakeLength = 120;
      wakeWidth = 15;
    } else {
      // Small tug / fishing / pleasure craft (~38m x 10m)
      this.addPart(g, this.boxUnit, this.matHullDark, [0, -2, 2.2], [10, 28, 4.4]);
      this.addPart(g, this.coneUnit, this.matHullDark, [0, 16, 2.2], [10, 8, 4.4]);
      this.addPart(g, this.boxUnit, this.matIvory, [0, 2, 6.4], [7.2, 11, 4.4]);
      this.addPart(g, this.boxUnit, this.matGold, [0, -2, 9.6], [2.4, 2.8, 2.6]);
      sternY = -16;
      wakeLength = 52;
      wakeWidth = 9;
    }

    const wake = new THREE.Mesh(this.wakeGeo, this.matWake);
    wake.position.set(0, sternY, 0.35);
    wake.scale.set(wakeWidth, wakeLength, 1);
    wake.visible = false;
    g.add(wake);

    return { group: g, wake };
  }

  dispose(): void {
    for (const geo of this.geometries) geo.dispose();
    for (const mat of this.materials) mat.dispose();
    this.geometries = [];
    this.materials = [];
  }
}

export class ThreeModelsLayer implements CustomLayerInterface {
  id = 'models-3d-layer';
  type: 'custom' = 'custom';
  renderingMode: '3d' = '3d';

  private map: MapLibreMap | null = null;
  private renderer: THREE.WebGLRenderer | null = null;
  private scene = new THREE.Scene();
  private camera = new THREE.Camera();
  private factory = new ProceduralMeshFactory();
  private pool = new Map<string, PoolEntry>();
  private frameCounter = 0;

  // Pre-allocated altitude drop-line buffer (up to MAX_3D_ENTITIES * 2 vertices)
  private dropLinePositions = new Float32Array(MAX_3D_ENTITIES * 2 * 3);
  private dropLineGeometry: THREE.BufferGeometry;
  private dropLineMaterial: THREE.LineBasicMaterial;
  private dropLines: THREE.LineSegments;

  private enabled = true;
  private showAircraft = false;
  private showVessels = false;
  private aircraftData: GeoJSONFeatureCollection = { type: 'FeatureCollection', features: [] };
  private vesselsData: GeoJSONFeatureCollection = { type: 'FeatureCollection', features: [] };

  // Scratch matrix & basis arrays (zero per-frame GC churn)
  private tmpMat = new THREE.Matrix4();
  private projMat = new THREE.Matrix4();

  constructor() {
    this.camera.matrixAutoUpdate = false;

    // Crisp dual directional + hemisphere architectural lighting
    const hemi = new THREE.HemisphereLight(0xf6f0dc, 0x1c2538, 1.35);
    this.scene.add(hemi);

    const sun = new THREE.DirectionalLight(0xfff6dd, 1.25);
    sun.position.set(0.6, -0.7, 1.4);
    this.scene.add(sun);

    const rim = new THREE.DirectionalLight(0x7dd3fc, 0.45);
    rim.position.set(-0.8, 0.6, 0.7);
    this.scene.add(rim);

    this.dropLineGeometry = new THREE.BufferGeometry();
    this.dropLineGeometry.setAttribute(
      'position',
      new THREE.BufferAttribute(this.dropLinePositions, 3),
    );
    this.dropLineGeometry.setDrawRange(0, 0);
    this.dropLineMaterial = new THREE.LineBasicMaterial({
      color: 0xf2be42,
      transparent: true,
      opacity: 0.55,
    });
    this.dropLines = new THREE.LineSegments(this.dropLineGeometry, this.dropLineMaterial);
    this.dropLines.frustumCulled = false;
    this.scene.add(this.dropLines);
  }

  setEnabled(enabled: boolean): void {
    this.enabled = enabled;
    this.map?.triggerRepaint();
  }

  setData(
    aircraft: GeoJSONFeatureCollection,
    showAircraft: boolean,
    vessels: GeoJSONFeatureCollection,
    showVessels: boolean,
  ): void {
    this.aircraftData = aircraft;
    this.showAircraft = showAircraft;
    this.vesselsData = vessels;
    this.showVessels = showVessels;
    this.map?.triggerRepaint();
  }

  onAdd(map: MapLibreMap, gl: WebGLRenderingContext | WebGL2RenderingContext): void {
    this.map = map;
    try {
      this.renderer = new THREE.WebGLRenderer({
        canvas: map.getCanvas(),
        context: gl,
        antialias: true,
      });
      this.renderer.autoClear = false;
      this.renderer.setPixelRatio(1);
      this.renderer.shadowMap.enabled = false;
    } catch {
      this.renderer = null;
    }
  }

  onRemove(): void {
    for (const entry of this.pool.values()) {
      this.scene.remove(entry.group);
    }
    this.pool.clear();
    this.factory.dispose();
    this.dropLineGeometry.dispose();
    this.dropLineMaterial.dispose();
    this.renderer = null;
    this.map = null;
  }

  private getZoomScaleMultiplier(zoom: number): number {
    // Realistic physical meters at zoom >= 15.5, scaling up smoothly for readability at 10.5..15.5
    if (zoom >= 15.5) return 1.0;
    const t = Math.max(0, Math.min(1, (15.5 - zoom) / 5.0));
    return 1.0 + t * t * 3.2;
  }

  private placeTransform(
    group: THREE.Group,
    mercX: number,
    mercY: number,
    mercZ: number,
    scaleMerc: number,
    headingDeg: number,
    pitchDeg: number,
  ): void {
    const h = (headingDeg * Math.PI) / 180;
    const p = (pitchDeg * Math.PI) / 180;
    const sinH = Math.sin(h);
    const cosH = Math.cos(h);
    const sinP = Math.sin(p);
    const cosP = Math.cos(p);

    // Mercator basis: +X = East, +Y = South (-Y = North), +Z = Up
    // Local +X = Starboard (R), +Y = Nose/Bow (F'), +Z = Dorsal Up (U')
    const rx = cosH;
    const ry = sinH;
    const rz = 0;

    const fx = cosP * sinH;
    const fy = -cosP * cosH;
    const fz = sinP;

    const ux = -sinP * sinH;
    const uy = sinP * cosH;
    const uz = cosP;

    const s = scaleMerc;
    this.tmpMat.set(
      rx * s, fx * s, ux * s, mercX,
      ry * s, fy * s, uy * s, mercY,
      rz * s, fz * s, uz * s, mercZ,
      0, 0, 0, 1,
    );
    group.matrixAutoUpdate = false;
    group.matrix.copy(this.tmpMat);
    group.matrixWorldNeedsUpdate = true;
  }

  render(gl: WebGLRenderingContext | WebGL2RenderingContext, options: CustomRenderMethodInput): void {
    const map = this.map;
    const renderer = this.renderer;
    if (!map || !renderer || !this.enabled) return;

    const zoom = map.getZoom();
    if (zoom < MIN_3D_ZOOM) return;
    if (!this.showAircraft && !this.showVessels) return;

    const rawMatrix = (options?.defaultProjectionData?.mainMatrix ??
      options?.modelViewProjectionMatrix) as ArrayLike<number> | undefined;
    if (!rawMatrix || rawMatrix.length < 16) return;

    this.frameCounter += 1;
    const frame = this.frameCounter;

    // Padded viewport bounds for fast culling
    const bounds = map.getBounds();
    const center = map.getCenter();
    const sw = bounds.getSouthWest();
    const ne = bounds.getNorthEast();
    const padLat = Math.max(0.08, (ne.lat - sw.lat) * 0.22);
    const padLon = Math.max(0.08, (ne.lng - sw.lng) * 0.22);
    const minLat = sw.lat - padLat;
    const maxLat = ne.lat + padLat;
    const minLon = sw.lng - padLon;
    const maxLon = ne.lng + padLon;

    interface Candidate {
      key: string;
      kind: 'aircraft' | 'vessel';
      lon: number;
      lat: number;
      distSq: number;
      props: Record<string, unknown>;
    }

    const visible: Candidate[] = [];

    if (this.showAircraft && this.aircraftData.features.length > 0) {
      for (const feat of this.aircraftData.features) {
        if (feat.geometry?.type !== 'Point') continue;
        const coords = feat.geometry.coordinates as [number, number];
        if (!Array.isArray(coords) || coords.length < 2) continue;
        const [lon, lat] = coords;
        if (lat < minLat || lat > maxLat || lon < minLon || lon > maxLon) continue;
        const props = feat.properties ?? {};
        const hex = String(props.hex ?? props.callsign ?? `${lon.toFixed(4)},${lat.toFixed(4)}`);
        const dLat = lat - center.lat;
        const dLon = lon - center.lng;
        visible.push({
          key: `ac:${hex}`,
          kind: 'aircraft',
          lon,
          lat,
          distSq: dLat * dLat + dLon * dLon,
          props,
        });
      }
    }

    if (this.showVessels && this.vesselsData.features.length > 0) {
      for (const feat of this.vesselsData.features) {
        if (feat.geometry?.type !== 'Point') continue;
        const coords = feat.geometry.coordinates as [number, number];
        if (!Array.isArray(coords) || coords.length < 2) continue;
        const [lon, lat] = coords;
        if (lat < minLat || lat > maxLat || lon < minLon || lon > maxLon) continue;
        const props = feat.properties ?? {};
        const mmsi = String(props.mmsi ?? props.name ?? `${lon.toFixed(4)},${lat.toFixed(4)}`);
        const dLat = lat - center.lat;
        const dLon = lon - center.lng;
        visible.push({
          key: `vs:${mmsi}`,
          kind: 'vessel',
          lon,
          lat,
          distSq: dLat * dLat + dLon * dLon,
          props,
        });
      }
    }

    if (visible.length === 0 && this.pool.size === 0) return;

    if (visible.length > MAX_3D_ENTITIES) {
      visible.sort((a, b) => a.distSq - b.distSq);
      visible.length = MAX_3D_ENTITIES;
    }

    const scaleMult = this.getZoomScaleMultiplier(zoom);
    const nowSec = performance.now() * 0.001;
    let dropVertexCount = 0;
    let hasAnimatedRotor = false;

    for (const item of visible) {
      // MapLibre v5 queryTerrainElevation already includes terrain exaggeration!
      let groundElevM = 0;
      try {
        const queried = map.queryTerrainElevation([item.lon, item.lat]);
        if (queried !== null && Number.isFinite(queried)) {
          groundElevM = queried;
        }
      } catch {
        groundElevM = 0;
      }

      if (item.kind === 'aircraft') {
        const isMil = Boolean(item.props.is_military);
        const variant = classifyAircraft(item.props);
        const variantKey = `ac:${variant}:${isMil ? 1 : 0}`;
        let entry = this.pool.get(item.key);
        if (!entry || entry.variant !== variantKey) {
          if (entry) this.scene.remove(entry.group);
          const built = this.factory.createAircraft(variant, isMil);
          entry = {
            group: built.group,
            variant: variantKey,
            rotor: built.rotor,
            lastSeenFrame: frame,
          };
          this.pool.set(item.key, entry);
          this.scene.add(entry.group);
        }
        entry.lastSeenFrame = frame;
        entry.group.visible = true;

        const onGround = Boolean(item.props.on_ground);
        const rawAltFt =
          item.props.altitude_ft !== undefined && item.props.altitude_ft !== null
            ? Number(item.props.altitude_ft)
            : null;
        const altM = onGround
          ? groundElevM + 1.5
          : rawAltFt !== null && Number.isFinite(rawAltFt)
            ? Math.max(groundElevM + 2.0, rawAltFt * 0.3048)
            : groundElevM + 150;

        const headingDeg = Number(item.props.heading_deg ?? item.props.track ?? 0) || 0;
        const vrateFpm = Number(item.props.vertical_rate_fpm ?? 0) || 0;
        const pitchDeg = onGround
          ? 0
          : Math.max(-1, Math.min(1, vrateFpm / 2500)) * 12;

        const merc = maplibregl.MercatorCoordinate.fromLngLat([item.lon, item.lat], altM);
        const meterUnit = merc.meterInMercatorCoordinateUnits();
        this.placeTransform(
          entry.group,
          merc.x,
          merc.y,
          merc.z ?? 0,
          meterUnit * scaleMult,
          headingDeg,
          pitchDeg,
        );

        if (entry.rotor) {
          entry.rotor.rotation.z = (nowSec * 14.0) % (Math.PI * 2);
          hasAnimatedRotor = true;
        }

        // Subtle vertical altitude drop-line for airborne aircraft
        if (!onGround && altM > groundElevM + 20 && dropVertexCount + 2 <= MAX_3D_ENTITIES * 2) {
          const groundMerc = maplibregl.MercatorCoordinate.fromLngLat(
            [item.lon, item.lat],
            groundElevM,
          );
          const off = dropVertexCount * 3;
          this.dropLinePositions[off] = merc.x;
          this.dropLinePositions[off + 1] = merc.y;
          this.dropLinePositions[off + 2] = merc.z ?? 0;
          this.dropLinePositions[off + 3] = groundMerc.x;
          this.dropLinePositions[off + 4] = groundMerc.y;
          this.dropLinePositions[off + 5] = groundMerc.z ?? 0;
          dropVertexCount += 2;
        }
      } else {
        const variant = classifyVessel(item.props);
        const variantKey = `vs:${variant}`;
        let entry = this.pool.get(item.key);
        if (!entry || entry.variant !== variantKey) {
          if (entry) this.scene.remove(entry.group);
          const built = this.factory.createVessel(variant);
          entry = {
            group: built.group,
            variant: variantKey,
            wake: built.wake,
            lastSeenFrame: frame,
          };
          this.pool.set(item.key, entry);
          this.scene.add(entry.group);
        }
        entry.lastSeenFrame = frame;
        entry.group.visible = true;

        const headingDeg =
          Number(
            item.props.true_heading_deg ??
              item.props.heading_deg ??
              item.props.cog_deg ??
              0,
          ) || 0;
        const sogKt = Number(item.props.sog_kt ?? 0) || 0;
        if (entry.wake) {
          entry.wake.visible = sogKt > 1.5;
        }

        const waterElevM = Math.max(0, groundElevM) + 0.5;
        const merc = maplibregl.MercatorCoordinate.fromLngLat(
          [item.lon, item.lat],
          waterElevM,
        );
        const meterUnit = merc.meterInMercatorCoordinateUnits();
        // Ships are physically larger than planes so scale multiplier stays slightly tighter
        const shipMult = 1.0 + (scaleMult - 1.0) * 0.55;
        this.placeTransform(
          entry.group,
          merc.x,
          merc.y,
          merc.z ?? 0,
          meterUnit * shipMult,
          headingDeg,
          0,
        );
      }
    }

    // Hide/prune entries outside viewport
    for (const [key, entry] of this.pool.entries()) {
      if (entry.lastSeenFrame !== frame) {
        entry.group.visible = false;
        if (frame - entry.lastSeenFrame > 180) {
          this.scene.remove(entry.group);
          this.pool.delete(key);
        }
      }
    }

    // Update altitude drop-lines geometry
    this.dropLineGeometry.setDrawRange(0, dropVertexCount);
    if (dropVertexCount > 0) {
      const posAttr = this.dropLineGeometry.getAttribute('position') as THREE.BufferAttribute;
      posAttr.needsUpdate = true;
    }

    // Render Three.js scene onto shared MapLibre WebGL context without corrupting GL state
    try {
      this.projMat.fromArray(rawMatrix as number[]);
      this.camera.projectionMatrix.copy(this.projMat);
      this.camera.matrixWorldInverse.identity();
      renderer.resetState();
      renderer.setViewport(0, 0, gl.drawingBufferWidth, gl.drawingBufferHeight);
      renderer.render(this.scene, this.camera);
    } catch {
      // Never propagate WebGL error into MapLibre render loop
    }

    if (hasAnimatedRotor) {
      map.triggerRepaint();
    }
  }
}
