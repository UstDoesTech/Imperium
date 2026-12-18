// The 2D plan: the same city as a surveyor's drawing. Used when WebGL is missing, on
// request, and by anyone who prefers a list they can tab through.
import type { State } from './api'
import type { Selection } from './City'

const TITLES: Record<string, string> = {
  roma: 'Roma', palatium: 'Palatium', castra: 'Castra', provinciae: 'Provinciae',
  system: 'Tabularium', aegyptus: 'Aegyptus',
}

export default function Plan({ state, selection, onSelect }: {
  state: State; selection: Selection; onSelect: (s: Selection) => void
}) {
  const denied = state.last_denied
  return (
    <div className="plan" role="tree" aria-label="Plan of Rome">
      {state.world.catalogs.map(c => (
        <section key={c.name} role="treeitem" aria-expanded="true"
          className={['district', c.can_use ? 'open' : 'locked', c.owned ? 'owned' : '',
            denied === c.name ? 'denied' : '', selection?.fqn === c.name ? 'selected' : ''].join(' ')}>
          <button className="district-name" onClick={() => onSelect({ kind: 'catalog', fqn: c.name })}>
            {TITLES[c.name] ?? c.name}
            <span>{c.can_use ? (c.owned ? 'yours' : 'open to you') : 'closed to you'}</span>
          </button>
          <div className="rooms">
            {c.schemas.map(s => (
              <div key={s.fqn} className={['room', s.can_use ? 'open' : 'locked',
                denied === s.fqn ? 'denied' : '', selection?.fqn === s.fqn ? 'selected' : ''].join(' ')}>
                <button className="room-name" onClick={() => onSelect({ kind: 'schema', fqn: s.fqn })}>{s.name}</button>
                <ul>
                  {s.objects.map(o => (
                    <li key={o.fqn}>
                      <button onClick={() => onSelect({ kind: 'object', fqn: o.fqn })}
                        className={['mark', o.owned ? 'owned' : o.can_select ? 'readable' : 'closed',
                          o.type === 'VIEW' ? 'view' : '', denied === o.fqn ? 'denied' : '',
                          selection?.fqn === o.fqn ? 'selected' : ''].join(' ')}>
                        {o.name}{o.type === 'VIEW' ? ' (view)' : ''}
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </section>
      ))}
    </div>
  )
}
