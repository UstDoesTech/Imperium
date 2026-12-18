// What the selected place is, who owns it, and what you may do there.
import type { Catalog, Obj, Schema, State } from './api'
import type { Selection } from './City'

type Found = { catalog: Catalog; schema?: Schema; obj?: Obj }

export function find(state: State, sel: Selection): Found | null {
  if (!sel) return null
  for (const c of state.world.catalogs) {
    if (sel.kind === 'catalog' && c.name === sel.fqn) return { catalog: c }
    for (const s of c.schemas) {
      if (sel.kind === 'schema' && s.fqn === sel.fqn) return { catalog: c, schema: s }
      for (const o of s.objects) if (o.fqn === sel.fqn) return { catalog: c, schema: s, obj: o }
    }
  }
  return null
}

function Right({ ok, children }: { ok: boolean; children: React.ReactNode }) {
  return <li className={ok ? 'right yes' : 'right no'}>{ok ? 'Yes' : 'No'}<span>{children}</span></li>
}

export default function Inspector({ state, selection, onQuery, onPetition, onSql }: {
  state: State; selection: Selection
  onQuery: (fqn: string) => void
  onPetition: (privilege: string, type: string, name: string) => void
  onSql: (sql: string) => void
}) {
  const f = find(state, selection)
  if (!f) {
    return <p className="inspector-empty">Select a district, temple or stele to see who owns it and what you may do there.</p>
  }
  const { catalog: c, schema: s, obj: o } = f
  if (o) {
    return (
      <div className="inspector">
        <h3>{o.fqn}</h3>
        <p className="meta">{o.type === 'VIEW' ? 'View' : 'Table'} owned by {o.owner}{o.owned ? ' (you)' : ''}</p>
        {o.comment ? <p className="comment">{o.comment}</p> : null}
        <ul className="rights">
          <Right ok={c.can_use}>USE CATALOG on {c.name}</Right>
          <Right ok={!!s?.can_use}>USE SCHEMA on {s?.fqn}</Right>
          <Right ok={o.can_select}>SELECT</Right>
          {o.type !== 'VIEW' ? <Right ok={o.can_modify}>MODIFY</Right> : null}
          <Right ok={o.can_manage}>Grant to others</Right>
        </ul>
        {o.row_filter ? <p className="policy">A row filter decides which rows each reader sees.</p> : null}
        {o.masks.length ? <p className="policy">Masked for most readers: {o.masks.join(', ')}.</p> : null}
        {o.type === 'VIEW' ? <p className="policy">Reads the tables beneath it with its owner's rights.</p> : null}
        <div className="actions">
          <button className="primary" onClick={() => onQuery(o.fqn)}>Query it</button>
          {o.can_select ? <button onClick={() => onSql(`DESCRIBE HISTORY ${o.fqn}`)}>Show history</button> : null}
          {o.can_manage ? <button onClick={() => onSql(`SHOW GRANTS ON TABLE ${o.fqn}`)}>Show grants</button> : null}
          {!o.can_select ? <button onClick={() => onPetition('SELECT', 'TABLE', o.fqn)}>Petition for SELECT</button> : null}
        </div>
      </div>
    )
  }
  if (s) {
    return (
      <div className="inspector">
        <h3>{s.fqn}</h3>
        <p className="meta">Schema owned by {s.owner}{s.owned ? ' (you)' : ''}</p>
        <ul className="rights">
          <Right ok={c.can_use}>USE CATALOG on {c.name}</Right>
          <Right ok={s.can_use}>USE SCHEMA</Right>
        </ul>
        <p className="policy">{s.objects.length} objects inside. A SELECT granted here reaches every one, including any added later.</p>
        {!s.can_use ? <div className="actions"><button onClick={() => onPetition('USE SCHEMA', 'SCHEMA', s.fqn)}>Petition for USE SCHEMA</button></div> : null}
      </div>
    )
  }
  return (
    <div className="inspector">
      <h3>{c.name}</h3>
      <p className="meta">Catalog owned by {c.owner}{c.owned ? ' (you)' : ''}</p>
      {c.comment ? <p className="comment">{c.comment}</p> : null}
      <ul className="rights"><Right ok={c.can_use}>USE CATALOG</Right></ul>
      {!c.can_use
        ? <p className="policy">No rule forbids you. Nobody has granted you entry, and in Unity Catalog that is the only lock.</p>
        : null}
      {!c.can_use ? <div className="actions"><button onClick={() => onPetition('USE CATALOG', 'CATALOG', c.name)}>Petition for USE CATALOG</button></div> : null}
    </div>
  )
}
