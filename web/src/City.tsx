// Rome in three.js. Catalogs are walled districts, schemas are temples, tables and views
// are stelae in front of them. Walls stand where you lack USE CATALOG; dark doors where you
// lack USE SCHEMA; a stele is bronze-green when you can SELECT it and ochre when you own it.
import { Canvas, useFrame, type ThreeEvent } from '@react-three/fiber'
import { Edges, Html, OrbitControls } from '@react-three/drei'
import { useMemo, useRef, useState } from 'react'
import * as THREE from 'three'
import type { Catalog, Obj, Schema, State } from './api'
import { C } from './palette'

export type Selection = { kind: 'catalog' | 'schema' | 'object'; fqn: string } | null

type Spot = { x: number; z: number; y: number; w: number; d: number; title: string }

// Placed roughly as Rome lay: the Palatine to the south-east of the Forum, the army to the
// north, the provinces west, the archive by the Forum, Egypt across the sea.
const KNOWN: Record<string, Omit<Spot, 'y'> & { y?: number }> = {
  roma: { x: 0, z: 0, w: 17, d: 12, title: 'Roma' },
  palatium: { x: 15, z: 2, y: 1.4, w: 10, d: 8, title: 'Palatium' },
  castra: { x: -6, z: -15, w: 12, d: 7, title: 'Castra' },
  provinciae: { x: -19, z: 1, w: 11, d: 11, title: 'Provinciae' },
  system: { x: 9, z: -12, w: 8, d: 6, title: 'Tabularium' },
  aegyptus: { x: 5, z: 19, w: 10, d: 7, title: 'Aegyptus' },
}

function layout(cats: Catalog[]): Record<string, Spot> {
  const out: Record<string, Spot> = {}
  let i = 0
  for (const c of cats) {
    const k = KNOWN[c.name]
    if (k) out[c.name] = { y: 0, ...k }
    else {
      const a = (i++ / Math.max(1, cats.length)) * Math.PI * 2
      out[c.name] = { x: Math.cos(a) * 30, z: Math.sin(a) * 22, y: 0, w: 9, d: 7, title: c.name }
    }
  }
  return out
}

function Pulse({ active, color, children }: { active: boolean; color: string; children: React.ReactNode }) {
  // Flashes the group's materials when the player was just refused here.
  const ref = useRef<THREE.Group>(null)
  const started = useRef(0)
  const was = useRef(false)
  useFrame(({ clock }) => {
    if (active && !was.current) started.current = clock.elapsedTime
    was.current = active
    const g = ref.current
    if (!g) return
    const t = clock.elapsedTime - started.current
    const k = active && t < 2.4 ? Math.max(0, Math.sin(t * 7)) * (1 - t / 2.4) : 0
    g.traverse(o => {
      const m = (o as THREE.Mesh).material as THREE.MeshStandardMaterial | undefined
      if (m && 'emissive' in m) { m.emissive.set(color); m.emissiveIntensity = k * 1.6 }
    })
  })
  return <group ref={ref}>{children}</group>
}

function Label({ text, sub, position, strong }: { text: string; sub?: string; position: [number, number, number]; strong?: boolean }) {
  return (
    <Html position={position} center distanceFactor={48} zIndexRange={[10, 0]} style={{ pointerEvents: 'none' }}>
      <div className={strong ? 'map-label strong' : 'map-label'}>
        {text}{sub ? <span>{sub}</span> : null}
      </div>
    </Html>
  )
}

function Stele({ o, x, z, selected, denied, onSelect }: {
  o: Obj; x: number; z: number; selected: boolean; denied: boolean; onSelect: (s: Selection) => void
}) {
  const [hover, setHover] = useState(false)
  const color = o.owned ? C.ochre : o.can_select ? C.verdigris : C.shade
  const click = (e: ThreeEvent<MouseEvent>) => { e.stopPropagation(); onSelect({ kind: 'object', fqn: o.fqn }) }
  const props = {
    onClick: click, castShadow: true,
    onPointerOver: (e: ThreeEvent<PointerEvent>) => { e.stopPropagation(); setHover(true); document.body.style.cursor = 'pointer' },
    onPointerOut: () => { setHover(false); document.body.style.cursor = '' },
  }
  const mat = <meshStandardMaterial color={color} roughness={0.55} metalness={o.can_select ? 0.35 : 0.05} />
  return (
    <Pulse active={denied} color={C.refusal}>
      <group position={[x, 0, z]}>
        {o.type === 'VIEW'
          ? <mesh {...props} position={[0, 0.5, 0]}><cylinderGeometry args={[0.26, 0.26, 1, 16]} />{mat}
              {selected || hover ? <Edges color={C.blue} /> : null}</mesh>
          : <mesh {...props} position={[0, 0.55, 0]}><boxGeometry args={[0.55, 1.1, 0.24]} />{mat}
              {selected || hover ? <Edges color={C.blue} /> : null}</mesh>}
        {o.row_filter || o.masks.length
          ? <mesh position={[0, o.type === 'VIEW' ? 1.08 : 1.16, 0]}><sphereGeometry args={[0.11, 12, 12]} />
              <meshStandardMaterial color={C.blue} /></mesh> : null}
        {hover || selected ? <Label text={o.name} sub={o.type === 'VIEW' ? 'view' : 'table'} position={[0, 1.9, 0]} strong /> : null}
      </group>
    </Pulse>
  )
}

function Temple({ s, x, z, selection, denied, onSelect, compact }: {
  s: Schema; x: number; z: number; selection: Selection; denied: string | null; onSelect: (s: Selection) => void
  compact: boolean
}) {
  const open = s.can_use
  const marble = open ? C.marble : C.slate
  const roof = useMemo(() => {
    const shape = new THREE.Shape()
    shape.moveTo(-1.55, 0); shape.lineTo(1.55, 0); shape.lineTo(0, 0.7); shape.closePath()
    return new THREE.ExtrudeGeometry(shape, { depth: 2.2, bevelEnabled: false })
  }, [])
  const select = (e: ThreeEvent<MouseEvent>) => { e.stopPropagation(); onSelect({ kind: 'schema', fqn: s.fqn }) }
  const selected = selection?.fqn === s.fqn
  const cols = [-1.2, -0.6, 0, 0.6, 1.2]
  return (
    <group position={[x, 0, z]}>
      <Pulse active={denied === s.fqn} color={C.refusal}>
        <group onClick={select}>
          <mesh position={[0, 0.15, -0.6]} receiveShadow castShadow><boxGeometry args={[3.4, 0.3, 2.8]} />
            <meshStandardMaterial color={marble} roughness={0.9} />{selected ? <Edges color={C.blue} /> : null}</mesh>
          <mesh position={[0, 1.0, -1.0]} castShadow><boxGeometry args={[2.6, 1.4, 1.6]} />
            <meshStandardMaterial color={marble} roughness={0.85} /></mesh>
          {cols.map(cx => (
            <mesh key={cx} position={[cx, 1.0, 0.35]} castShadow><cylinderGeometry args={[0.12, 0.14, 1.4, 10]} />
              <meshStandardMaterial color={marble} roughness={0.8} /></mesh>
          ))}
          <mesh position={[0, 0.85, -0.18]}><boxGeometry args={[0.7, 1.0, 0.04]} />
            <meshStandardMaterial color={open ? C.verdigris : C.porphyryDeep} roughness={0.6} /></mesh>
          <mesh geometry={roof} position={[0, 1.7, -2.0]} castShadow>
            <meshStandardMaterial color={open ? C.terracotta : C.slateDark} roughness={0.9} /></mesh>
        </group>
      </Pulse>
      {!compact || selected ? <Label text={s.name} position={[0, 2.9, -0.8]} /> : null}
      {s.objects.map((o, i) => (
        <Stele key={o.fqn} o={o} x={(i - (s.objects.length - 1) / 2) * 0.95} z={1.35}
          selected={selection?.fqn === o.fqn} denied={denied === o.fqn} onSelect={onSelect} />
      ))}
    </group>
  )
}

function District({ c, spot, selection, denied, onSelect, compact }: {
  c: Catalog; spot: Spot; selection: Selection; denied: string | null; onSelect: (s: Selection) => void
  compact: boolean
}) {
  const open = c.can_use
  const n = c.schemas.length
  const cols = Math.max(1, Math.min(3, Math.ceil(Math.sqrt(n * 1.6))))
  const rows = Math.ceil(n / cols)
  const sx = spot.w / cols, sz = spot.d / Math.max(1, rows)
  const wallH = 1.1, t = 0.35
  const select = (e: ThreeEvent<MouseEvent>) => { e.stopPropagation(); onSelect({ kind: 'catalog', fqn: c.name }) }
  return (
    <group position={[spot.x, spot.y, spot.z]}>
      <Pulse active={denied === c.name} color={C.refusal}>
        <group onClick={select}>
          {spot.y > 0
            ? <mesh position={[0, -spot.y / 2, 0]} receiveShadow><boxGeometry args={[spot.w + 2.4, spot.y, spot.d + 2.4]} />
                <meshStandardMaterial color={C.hill} roughness={1} /></mesh> : null}
          <mesh position={[0, 0.06, 0]} receiveShadow>
            <boxGeometry args={[spot.w + 1.2, 0.12, spot.d + 1.2]} />
            <meshStandardMaterial color={open ? C.paving : C.pavingLocked} roughness={0.95} />
            {selection?.fqn === c.name ? <Edges color={C.blue} /> : c.owned ? <Edges color={C.ochre} /> : null}
          </mesh>
          {!open ? (
            <group>
              <mesh position={[0, wallH / 2, -(spot.d / 2 + 0.6)]} castShadow><boxGeometry args={[spot.w + 1.2, wallH, t]} />
                <meshStandardMaterial color={C.wall} roughness={0.95} /></mesh>
              <mesh position={[-(spot.w / 2 + 0.6), wallH / 2, 0]} castShadow><boxGeometry args={[t, wallH, spot.d + 1.2]} />
                <meshStandardMaterial color={C.wall} roughness={0.95} /></mesh>
              <mesh position={[spot.w / 2 + 0.6, wallH / 2, 0]} castShadow><boxGeometry args={[t, wallH, spot.d + 1.2]} />
                <meshStandardMaterial color={C.wall} roughness={0.95} /></mesh>
              <mesh position={[-(spot.w / 4 + 0.9), wallH / 2, spot.d / 2 + 0.6]} castShadow><boxGeometry args={[spot.w / 2 - 0.6, wallH, t]} />
                <meshStandardMaterial color={C.wall} roughness={0.95} /></mesh>
              <mesh position={[spot.w / 4 + 0.9, wallH / 2, spot.d / 2 + 0.6]} castShadow><boxGeometry args={[spot.w / 2 - 0.6, wallH, t]} />
                <meshStandardMaterial color={C.wall} roughness={0.95} /></mesh>
              <mesh position={[0, 0.85, spot.d / 2 + 0.6]} castShadow><boxGeometry args={[2.4, 1.7, 0.2]} />
                <meshStandardMaterial color={C.porphyry} roughness={0.5} metalness={0.2} /></mesh>
            </group>
          ) : null}
        </group>
      </Pulse>
      {c.schemas.map((s, i) => {
        const col = i % cols, row = Math.floor(i / cols)
        const x = -spot.w / 2 + sx * (col + 0.5)
        const z = -spot.d / 2 + sz * (row + 0.5) - 0.2
        return <Temple key={s.fqn} s={s} x={x} z={z} selection={selection} denied={denied} onSelect={onSelect} compact={compact} />
      })}
      <Label text={spot.title} sub={compact ? undefined : open ? (c.owned ? 'yours' : 'open to you') : 'closed to you'}
        position={[0, 2.6, spot.d / 2 + 0.6]} strong />
    </group>
  )
}

export default function City({ state, selection, onSelect }: {
  state: State; selection: Selection; onSelect: (s: Selection) => void
}) {
  const spots = useMemo(() => layout(state.world.catalogs), [state.world.catalogs])
  const exiled = state.status !== 'active'
  const compact = typeof window !== 'undefined' && window.innerWidth < 700
  const reduced = typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  return (
    <Canvas shadows dpr={[1, 2]} camera={{ position: [22, 44, 52], fov: 40 }}
      onPointerMissed={() => onSelect(null)} aria-label="Map of Rome: districts are catalogs, temples are schemas, stelae are tables and views">
      <color attach="background" args={[exiled ? C.exileSky : C.sky]} />
      <fog attach="fog" args={[exiled ? C.exileSky : C.sky, exiled ? 30 : 60, exiled ? 75 : 130]} />
      <hemisphereLight args={[C.sky, C.hill, exiled ? 0.45 : 0.9]} />
      <directionalLight position={[18, 30, 14]} intensity={exiled ? 0.6 : 1.6} castShadow
        shadow-mapSize={[1024, 1024]} shadow-camera-left={-40} shadow-camera-right={40}
        shadow-camera-top={40} shadow-camera-bottom={-40} />
      <mesh rotation-x={-Math.PI / 2} position={[0, -0.02, -6]} receiveShadow>
        <planeGeometry args={[120, 44]} /><meshStandardMaterial color={C.land} roughness={1} />
      </mesh>
      <mesh rotation-x={-Math.PI / 2} position={[0, -0.05, 30]}>
        <planeGeometry args={[160, 40]} /><meshStandardMaterial color={C.sea} roughness={0.35} metalness={0.15} />
      </mesh>
      <mesh rotation-x={-Math.PI / 2} rotation-z={0.5} position={[-9.5, -0.01, -2]}>
        <planeGeometry args={[1.6, 40]} /><meshStandardMaterial color={C.sea} roughness={0.4} />
      </mesh>
      {state.world.catalogs.map(c => (
        <District key={c.name} c={c} spot={spots[c.name]} selection={selection}
          denied={state.last_denied} onSelect={onSelect} compact={compact} />
      ))}
      <OrbitControls makeDefault target={[-2, 0, 5]} maxPolarAngle={1.2} minDistance={14} maxDistance={95}
        enableDamping={!reduced} />
    </Canvas>
  )
}
