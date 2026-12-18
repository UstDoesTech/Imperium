import { useEffect, useState } from 'react'
import type { Action, ActResult, State, Table } from '../api'

export type Run = (a: Action) => Promise<ActResult | null>

export function ResultTable({ t, caption }: { t: Table | null | undefined; caption?: string }) {
  if (!t) return null
  if (!t.columns.length) return <p className="quiet">Done.</p>
  const isError = t.columns.length === 1 && t.columns[0] === 'error'
  return (
    <div className={isError ? 'result error' : 'result'}>
      <table>
        {caption ? <caption>{caption}</caption> : null}
        <thead><tr>{t.columns.map(c => <th key={c} scope="col">{c}</th>)}</tr></thead>
        <tbody>
          {t.rows.map((r, i) => (
            <tr key={i}>{r.map((v, j) => <td key={j} className={typeof v === 'number' ? 'num' : ''}>
              {v === null ? <span className="null">NULL</span> : typeof v === 'number' ? v.toLocaleString('en-GB') : v}
            </td>)}</tr>
          ))}
        </tbody>
      </table>
      {t.truncated ? <p className="quiet">First 200 rows shown.</p> : null}
    </div>
  )
}

// ------------------------------------------------------------------------- missions
export function Missions({ state, run }: { state: State; run: Run }) {
  const [answers, setAnswers] = useState<Record<string, string>>({})
  if (state.status !== 'active') return <p className="quiet">No missions reach you here.</p>
  if (!state.missions.length) return <p className="quiet">Nothing is asked of you this year. End the year when you are ready.</p>
  return (
    <ol className="missions">
      {state.missions.map(m => (
        <li key={m.key}>
          <h3>{m.title}{m.repeat ? <span className="tag">every year</span> : null}</h3>
          <p>{m.prompt}</p>
          {m.hint ? <details><summary>Hint</summary><p>{m.hint}</p></details> : null}
          {m.kind === 'answer' ? (
            <form className="answer" onSubmit={e => { e.preventDefault(); run({ action: 'answer', mission: m.id, value: answers[m.key] ?? '' }) }}>
              <label className="sr" htmlFor={`a-${m.key}`}>Answer for {m.title}</label>
              <input id={`a-${m.key}`} value={answers[m.key] ?? ''} placeholder="Your answer"
                onChange={e => setAnswers({ ...answers, [m.key]: e.target.value })} />
              <button type="submit">Report to Augustus</button>
            </form>
          ) : <p className="quiet">Judged by what you do. It completes itself when it is done.</p>}
        </li>
      ))}
    </ol>
  )
}

// ------------------------------------------------------------------------- console
const EXAMPLES = [
  'SELECT tribus, COUNT(*) AS citizens FROM roma.census.cives GROUP BY tribus',
  'SELECT * FROM roma.acta.annona_publica ORDER BY year',
  'SHOW GRANTS ON TABLE roma.annona.horrea',
  'DESCRIBE HISTORY provinciae.gallia.tributum',
  'GRANT SELECT ON TABLE roma.annona.horrea TO `maecenas`',
]

export function Console({ run, sql, setSql, result }: {
  run: Run; sql: string; setSql: (s: string) => void; result: Table | null
}) {
  const go = () => sql.trim() && run({ action: 'sql', statement: sql })
  return (
    <div className="console">
      <label htmlFor="sql">SQL, run as you</label>
      <textarea id="sql" value={sql} spellCheck={false} rows={4}
        onChange={e => setSql(e.target.value)}
        onKeyDown={e => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); go() } }} />
      <div className="row">
        <button className="primary" onClick={go}>Run</button>
        <select aria-label="Example statements" value="" onChange={e => e.target.value && setSql(e.target.value)}>
          <option value="">Examples</option>
          {EXAMPLES.map(x => <option key={x} value={x}>{x.length > 60 ? x.slice(0, 58) + '...' : x}</option>)}
        </select>
      </div>
      <p className="quiet">SELECT, GRANT, REVOKE, ALTER ... OWNER TO, SHOW GRANTS, DESCRIBE HISTORY, DROP and UNDROP TABLE. Ctrl+Enter runs.</p>
      <ResultTable t={result} />
    </div>
  )
}

// ------------------------------------------------------------------------- Genie
export function Oracles({ state, run }: { state: State; run: Run }) {
  const spaces = state.world.genie
  const [space, setSpace] = useState(spaces[0]?.id ?? '')
  const [q, setQ] = useState('')
  const [answer, setAnswer] = useState<{ text: string; table: Table | null } | null>(null)
  const cur = spaces.find(s => s.id === space)
  const ask = async (question: string) => {
    if (!question.trim()) return
    const r = await run({ action: 'ask', space, question })
    setAnswer(r ? { text: r.genie ?? 'No answer.', table: r.result } : null)
  }
  return (
    <div className="oracles">
      <div className="spaces" role="radiogroup" aria-label="Genie spaces">
        {spaces.map(s => (
          <button key={s.id} role="radio" aria-checked={s.id === space}
            className={s.id === space ? 'chosen' : ''} onClick={() => { setSpace(s.id); setAnswer(null) }}>
            {s.title}<span>{s.level >= 2 ? 'you may ask' : 'closed to you'}</span>
          </button>
        ))}
      </div>
      {cur ? <p className="quiet">Reads {cur.tables.join(', ')}. Answers use your own permissions on these tables.</p> : null}
      <div className="chips">{cur?.samples.map(x => <button key={x} onClick={() => { setQ(x); ask(x) }}>{x}</button>)}</div>
      <form className="row" onSubmit={e => { e.preventDefault(); ask(q) }}>
        <label className="sr" htmlFor="genie-q">Question</label>
        <input id="genie-q" value={q} onChange={e => setQ(e.target.value)} placeholder="Ask in plain words" />
        <button className="primary" type="submit">Ask</button>
      </form>
      {answer ? <div className="genie-answer"><p>{answer.text}</p><ResultTable t={answer.table} /></div> : null}
    </div>
  )
}

// ------------------------------------------------------------------------- dashboards and jobs
export function Acta({ state, run }: { state: State; run: Run }) {
  const [who, setWho] = useState('cives_romani')
  const [level, setLevel] = useState('CAN_VIEW')
  const [view, setView] = useState<Record<string, Table | null> | null>(null)
  const [runas, setRunas] = useState<Record<string, string>>({})
  return (
    <div className="acta">
      {state.world.dashboards.map(d => (
        <section key={d.id}>
          <h3>{d.title}</h3>
          <p className="meta">
            {d.published ? `Published by ${d.publisher} with ${d.embed_credentials ? 'embedded credentials: viewers see what the publisher sees' : 'viewer credentials: viewers see what they may see'}` : 'Not published'}
          </p>
          <p className="quiet">Shared with: {Object.keys(d.acl).length ? Object.entries(d.acl).map(([k, v]) => `${k} (${v.replace('CAN_', 'can ').toLowerCase()})`).join(', ') : 'nobody yet'}</p>
          <p className="quiet">Datasets: {Object.entries(d.datasets).map(([k, v]) => `${k}: ${v}`).join(' | ')}</p>
          {d.level >= 4 ? (
            <>
              <div className="row">
                <label className="sr" htmlFor={`who-${d.id}`}>Share with</label>
                <select id={`who-${d.id}`} value={who} onChange={e => setWho(e.target.value)}>
                  {state.world.principals.map(p => <option key={p}>{p}</option>)}
                </select>
                <label className="sr" htmlFor={`lvl-${d.id}`}>Permission</label>
                <select id={`lvl-${d.id}`} value={level} onChange={e => setLevel(e.target.value)}>
                  <option value="CAN_VIEW">can view</option><option value="CAN_RUN">can run</option>
                  <option value="CAN_EDIT">can edit</option><option value="CAN_MANAGE">can manage</option>
                  <option value="none">remove</option>
                </select>
                <button onClick={() => run({ action: 'share', kind: 'dashboard', id: d.id, principal: who, level })}>Share</button>
              </div>
              <div className="row">
                <button onClick={() => run({ action: 'publish', dashboard: d.id, embed: true })}>Publish with my credentials</button>
                <button onClick={() => run({ action: 'publish', dashboard: d.id, embed: false })}>Publish with viewer credentials</button>
              </div>
            </>
          ) : null}
          {d.published && d.level >= 1
            ? <button className="primary" onClick={async () => { const r = await run({ action: 'view', dashboard: d.id }); setView(r?.datasets ?? null) }}>View it</button>
            : null}
          {view ? Object.entries(view).map(([k, t]) => <ResultTable key={k} t={t} caption={k} />) : null}
        </section>
      ))}
      {state.world.jobs.map(j => (
        <section key={j.name}>
          <h3>Job {j.name}</h3>
          <p className="meta">Runs as {j.run_as} ({j.run_as_kind.replace('_', ' ')}{j.run_as_active ? '' : ', cannot sign in'})</p>
          {j.level >= 4 ? (
            <div className="row">
              <label className="sr" htmlFor={`ra-${j.name}`}>Run as</label>
              <select id={`ra-${j.name}`} value={runas[j.name] ?? j.run_as} onChange={e => setRunas({ ...runas, [j.name]: e.target.value })}>
                {[...new Set([j.run_as, ...state.world.service_principals, state.player])].map(p => <option key={p}>{p}</option>)}
              </select>
              <button onClick={() => run({ action: 'runas', job: j.name, principal: runas[j.name] ?? j.run_as })}>Set run as</button>
            </div>
          ) : <p className="quiet">You cannot change this job.</p>}
          {j.level >= 2 ? <button onClick={() => run({ action: 'run', job: j.name })}>Run now</button> : null}
        </section>
      ))}
    </div>
  )
}

// ------------------------------------------------------------------------- petitions
export type Preset = { privilege: string; type: string; name: string } | null

export function Petitions({ state, run, preset }: { state: State; run: Run; preset: Preset }) {
  const [p, setP] = useState(preset ?? { privilege: 'SELECT', type: 'TABLE', name: '' })
  const [group, setGroup] = useState('quindecimviri')
  useEffect(() => { if (preset) setP(preset) }, [preset])
  return (
    <div className="petitions">
      <p>A libellus to Augustus. He grants exactly what you ask, to you personally, if your favour is high enough. Asking for the arcana imperii is remembered.</p>
      <form onSubmit={e => { e.preventDefault(); run({ action: 'petition', ...p }) }}>
        <div className="row">
          <label className="sr" htmlFor="pp">Privilege</label>
          <select id="pp" value={p.privilege} onChange={e => setP({ ...p, privilege: e.target.value })}>
            {['USE CATALOG', 'USE SCHEMA', 'SELECT', 'MODIFY', 'MANAGE'].map(x => <option key={x}>{x}</option>)}
          </select>
          <span>on</span>
          <label className="sr" htmlFor="pt">Type</label>
          <select id="pt" value={p.type} onChange={e => setP({ ...p, type: e.target.value })}>
            {['CATALOG', 'SCHEMA', 'TABLE', 'VIEW'].map(x => <option key={x}>{x}</option>)}
          </select>
        </div>
        <div className="row">
          <label className="sr" htmlFor="pn">Name</label>
          <input id="pn" value={p.name} onChange={e => setP({ ...p, name: e.target.value })} placeholder="roma.aerarium.rationes" />
          <button className="primary" type="submit">Petition</button>
        </div>
      </form>
      <h3>Ask to join a group</h3>
      <p className="quiet">Better than a personal grant: a group's access survives your changes of rank.</p>
      <form className="row" onSubmit={e => { e.preventDefault(); run({ action: 'join', group }) }}>
        <label className="sr" htmlFor="pg">Group</label>
        <select id="pg" value={group} onChange={e => setGroup(e.target.value)}>
          {state.world.group_names.map(g => <option key={g}>{g}</option>)}
        </select>
        <button type="submit">Ask to join</button>
      </form>
    </div>
  )
}

// ------------------------------------------------------------------------- records
export function Records({ state }: { state: State }) {
  const lines = [...state.log].reverse()
  return (
    <ol className="records" aria-label="Everything that has happened, newest first">
      {lines.map((l, i) => <li key={i} className={/DENIED|INSUFFICIENT|RUN_FAILED|DEMOTED|RELEGATIO|DEPORTATIO|CONDEMNED/.test(l.text) ? 'bad' : /PROMOTED|Mission complete|RECALLED/.test(l.text) ? 'good' : ''}>{l.text.trim()}</li>)}
    </ol>
  )
}
