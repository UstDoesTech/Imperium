import { lazy, Suspense, useCallback, useEffect, useMemo, useState } from 'react'
import { connect, type Action, type ActResult, type State, type Table, type Transport } from './api'
import type { Selection } from './City'
import Inspector from './Inspector'
import Plan from './Plan'
import { Acta, Console, Missions, Oracles, Petitions, Records, type Preset } from './panels'

const City = lazy(() => import('./City'))

const TABS = ['Missions', 'Console', 'Oracles', 'Acta', 'Petitions', 'Records'] as const
type Tab = typeof TABS[number]
const TAB_HELP: Record<Tab, string> = {
  Missions: 'What Augustus wants this year',
  Console: 'Run SQL as yourself',
  Oracles: 'Ask a Genie space',
  Acta: 'Dashboards and jobs',
  Petitions: 'Ask for access',
  Records: 'Everything that has happened',
}

function webglOk(): boolean {
  try {
    const c = document.createElement('canvas')
    return !!(c.getContext('webgl2') || c.getContext('webgl'))
  } catch { return false }
}

function Favour({ state }: { state: State }) {
  const t = state.thresholds
  const marks = [
    { v: t.deport_below, label: 'deportatio' }, { v: t.relegate_below, label: 'relegatio' },
    { v: t.demote_below, label: 'demotion' },
  ].filter(m => typeof m.v === 'number')
  const danger = state.favour < (t.demote_below ?? 30)
  return (
    <div className="favour" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={state.favour}
      aria-label={`Favour with Augustus: ${state.favour} of 100`}>
      <div className="favour-head"><span>Favour</span><strong>{state.favour}</strong></div>
      <div className="favour-bar">
        <div className={danger ? 'fill danger' : 'fill'} style={{ width: `${state.favour}%` }} />
        {marks.map(m => <i key={m.label} style={{ left: `${m.v}%` }} title={`Below ${m.v}: ${m.label}`} />)}
      </div>
    </div>
  )
}

function Ladder({ state }: { state: State }) {
  return (
    <ol className="ladder" aria-label="Rank">
      {state.ranks.map((r, i) => (
        <li key={r} className={i === state.rank_index ? 'here' : i < state.rank_index ? 'past' : ''}
          aria-current={i === state.rank_index ? 'step' : undefined}>{r}</li>
      ))}
    </ol>
  )
}

function EventCard({ state, onClose, run }: { state: State; onClose: () => void; run: (a: Action) => void }) {
  return (
    <div className="scrim" role="dialog" aria-modal="true" aria-labelledby="ev-year">
      <article className="event-card">
        <p id="ev-year" className="ev-year">{state.year_label}</p>
        {state.events.map(e => (
          <section key={e.title}>
            <h2>{e.title}</h2>
            <p>{e.text}</p>
            {e.lesson ? <p className="lesson">{e.lesson}</p> : null}
          </section>
        ))}
        {state.pending.map(p => (
          <div key={p.index} className="choice">
            <p>{p.prompt}</p>
            <div className="row">
              <button className="primary" onClick={() => run({ action: 'choose', index: p.index, yes: true })}>Yes</button>
              <button onClick={() => run({ action: 'choose', index: p.index, yes: false })}>No</button>
            </div>
          </div>
        ))}
        {!state.pending.length ? <button className="primary close" onClick={onClose} autoFocus>Continue</button> : null}
      </article>
    </div>
  )
}

export default function App() {
  const [tp, setTp] = useState<Transport | null>(null)
  const [boot, setBoot] = useState('Opening the gates')
  const [error, setError] = useState<string | null>(null)
  const [state, setState] = useState<State | null>(null)
  const [tab, setTab] = useState<Tab>('Missions')
  const [selection, setSelection] = useState<Selection>(null)
  const [sql, setSql] = useState('SELECT tribus, COUNT(*) AS citizens FROM roma.census.cives GROUP BY tribus')
  const [result, setResult] = useState<Table | null>(null)
  const [dispatch, setDispatch] = useState<string[]>([])
  const [seenYear, setSeenYear] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [preset, setPreset] = useState<Preset>(null)
  const canGL = useMemo(webglOk, [])
  const [view3d, setView3d] = useState(canGL)

  useEffect(() => {
    connect(setBoot).then(async t => { setTp(t); setState(await t.state()) })
      .catch(e => setError(String(e?.message ?? e)))
  }, [])

  const run = useCallback(async (a: Action): Promise<ActResult | null> => {
    if (!tp) return null
    setBusy(true)
    try {
      const r = await tp.act(a)
      setState(r.state)
      setDispatch(r.output.filter(l => l.trim() && !/^\s*(====|==|\*\*)/.test(l)))
      if (a.action === 'sql') setResult(r.result)
      return r
    } catch (e) {
      setDispatch([String((e as Error).message ?? e)])
      return null
    } finally { setBusy(false) }
  }, [tp])

  if (error) return (
    <main className="boot">
      <p className="boot-title">Imperium</p>
      <p>The game could not start: {error}</p>
      <p className="quiet">{state === null && tp === null
        ? 'The in-browser demo loads Python from cdn.jsdelivr.net. If that is blocked here, run the app locally or in Databricks instead.'
        : 'Reload the page to try again.'}</p>
    </main>
  )
  if (!state || !tp) return <main className="boot"><p className="boot-title">Imperium</p><p>{boot}...</p></main>

  const showCard = (state.events.length > 0 || state.pending.length > 0) && seenYear !== state.year && !state.over
  const query = (fqn: string) => {
    const s = `SELECT * FROM ${fqn} LIMIT 20`
    setSql(s); setTab('Console'); run({ action: 'sql', statement: s })
  }
  const petition = (privilege: string, type: string, name: string) => { setPreset({ privilege, type, name }); setTab('Petitions') }
  const sqlTo = (s: string) => { setSql(s); setTab('Console'); run({ action: 'sql', statement: s }) }

  return (
    <div className={`shell status-${state.status}`}>
      <header className="hud">
        <div className="brand">
          <span className="wordmark">Imperium</span>
          <span className="mode">{state.mode === 'databricks' ? 'Live workspace' : state.mode === 'demo' ? 'In-browser demo' : 'Practice Rome'}</span>
        </div>
        <p className="year" aria-live="polite">{state.year_label}</p>
        <Ladder state={state} />
        <Favour state={state} />
        <p className="wealth"><strong>{state.wealth.toLocaleString('en-GB')}</strong> sesterces</p>
        <button className="end" disabled={busy || state.over} onClick={() => run({ action: 'end' })}>
          End {state.year_label}
        </button>
      </header>

      {state.status === 'relegatus' ? (
        <div className="exile" role="status">
          <p>You are relegated to Tomis. Your user is deactivated: every grant you hold still exists, and none of them works. At favour {state.thresholds.recall_at} Augustus may recall you.</p>
          <button onClick={() => run({ action: 'letter' })}>Write a letter home</button>
        </div>
      ) : null}

      <main className="stage">
        <section className="map" aria-label="Rome">
          <div className="map-tools">
            {canGL ? (
              <div role="radiogroup" aria-label="Map view" className="seg">
                <button role="radio" aria-checked={view3d} className={view3d ? 'on' : ''} onClick={() => setView3d(true)}>City</button>
                <button role="radio" aria-checked={!view3d} className={!view3d ? 'on' : ''} onClick={() => setView3d(false)}>Plan</button>
              </div>
            ) : <span className="quiet">Plan view (3D is not available in this browser)</span>}
            <ul className="legend">
              <li><i className="k-open" />yours to read</li>
              <li><i className="k-own" />yours to grant</li>
              <li><i className="k-shut" />closed to you</li>
              <li><i className="k-policy" />filter or mask</li>
            </ul>
          </div>
          {canGL ? (
            // Kept mounted when hidden: tearing down a WebGL canvas with live labels is slow and fragile.
            <div className="city" hidden={!view3d}>
              <Suspense fallback={<p className="quiet pad">Raising the city...</p>}>
                <City state={state} selection={selection} onSelect={setSelection} />
              </Suspense>
            </div>
          ) : null}
          {!view3d ? <Plan state={state} selection={selection} onSelect={setSelection} /> : null}
          <aside className="inspector-wrap" aria-label="Selected place">
            <Inspector state={state} selection={selection} onQuery={query} onPetition={petition} onSql={sqlTo} />
          </aside>
        </section>

        <section className="desk">
          <nav className="tabs" role="tablist" aria-label="Your desk">
            {TABS.map(t => (
              <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? 'on' : ''}
                title={TAB_HELP[t]} onClick={() => setTab(t)}>
                {t}{t === 'Missions' && state.missions.length ? <span className="count">{state.missions.length}</span> : null}
              </button>
            ))}
          </nav>
          <div className="dispatch" aria-live="polite">
            {dispatch.length ? dispatch.map((l, i) => (
              <p key={i} className={/DENIED|INSUFFICIENT|RUN_FAILED|DEMOTED|RELEGATIO|DEPORTATIO|CONDEMNED|Wrong|Refused/.test(l) ? 'bad' : /PROMOTED|complete|Granted|RECALLED|enrolled/.test(l) ? 'good' : ''}>{l.trim()}</p>
            )) : <p className="quiet">{TAB_HELP[tab]}.</p>}
          </div>
          <div className="panel" role="tabpanel">
            {tab === 'Missions' && <Missions state={state} run={run} />}
            {tab === 'Console' && <Console run={run} sql={sql} setSql={setSql} result={result} />}
            {tab === 'Oracles' && <Oracles state={state} run={run} />}
            {tab === 'Acta' && <Acta state={state} run={run} />}
            {tab === 'Petitions' && <Petitions state={state} run={run} preset={preset} />}
            {tab === 'Records' && <Records state={state} />}
          </div>
        </section>
      </main>

      {showCard ? <EventCard state={state} run={a => { run(a) }} onClose={() => setSeenYear(state.year)} /> : null}

      {state.over ? (
        <div className="scrim" role="dialog" aria-modal="true" aria-labelledby="fin">
          <article className="event-card">
            <p className="ev-year">{state.year_label}</p>
            <h2 id="fin">{state.status === 'mortuus' ? 'Condemned' : state.status === 'deportatus' ? 'Deported' : 'Finis'}</h2>
            <p>You ended as {state.rank}, with favour {state.favour} and {state.wealth.toLocaleString('en-GB')} sesterces.
              {' '}{state.done.filter(d => !d.includes('@')).length} missions completed, {state.done.filter(d => d.includes('@')).length} annual returns filed.</p>
            <ol className="records short">{state.log.slice(-8).map((l, i) => <li key={i}>{l.text.trim()}</li>)}</ol>
            {state.mode !== 'databricks'
              ? <button className="primary" onClick={async () => { setState(await tp.restart()); setSeenYear(null); setDispatch([]); setResult(null) }}>Begin again in 27 BC</button>
              : null}
          </article>
        </div>
      ) : null}
    </div>
  )
}
