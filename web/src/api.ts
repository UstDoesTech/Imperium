// The game's JSON API, with two transports:
//   HTTP     the FastAPI backend inside a Databricks App (or uvicorn locally)
//   Pyodide  the same Python engine running in this browser tab (the demo build)

declare const __DEMO__: boolean

export type Table = { columns: string[]; rows: (string | number | null)[][]; truncated: boolean }

export type Obj = {
  name: string; fqn: string; type: 'TABLE' | 'VIEW' | string; owner: string; comment: string
  owned: boolean; can_select: boolean; can_modify: boolean; can_manage: boolean
  row_filter: boolean; masks: string[]; columns: string[]
}
export type Schema = { name: string; fqn: string; owner: string; owned: boolean; can_use: boolean; objects: Obj[] }
export type Catalog = { name: string; owner: string; comment: string; owned: boolean; can_use: boolean; schemas: Schema[] }

export type World = {
  catalogs: Catalog[]
  genie: { id: string; title: string; tables: string[]; level: number; samples: string[] }[]
  dashboards: {
    id: string; title: string; published: boolean; embed_credentials: boolean; publisher: string | null
    acl: Record<string, string>; level: number; datasets: Record<string, string>
  }[]
  jobs: { name: string; run_as: string; run_as_kind: string; run_as_active: boolean; level: number }[]
  groups: string[]; admins: string[]; principals: string[]; group_names: string[]; service_principals: string[]
}

export type Mission = {
  id: string; key: string; title: string; prompt: string; hint: string; lesson: string
  kind: 'answer' | 'action'; repeat?: string | null
}

export type State = {
  user?: string; mode?: string
  year: number; year_label: string; start_year: number; end_year: number
  player: string; rank: string; rank_index: number; ranks: string[]
  favour: number; wealth: number; status: 'active' | 'relegatus' | 'deportatus' | 'mortuus'
  flags: string[]; over: boolean; princeps: string
  thresholds: Record<string, number>
  missions: Mission[]; done: string[]
  events: { title: string; text: string; lesson: string }[]
  pending: { index: number; prompt: string }[]
  world: World
  last_denied: string | null
  log: { year: number | null; text: string }[]
}

export type ActResult = {
  output: string[]; result: Table | null; genie?: string
  datasets?: Record<string, Table | null>; state: State
}

export type Action = Record<string, unknown> & { action: string }

export interface Transport {
  label: string
  state(): Promise<State>
  act(a: Action): Promise<ActResult>
  restart(): Promise<State>
}

class Http implements Transport {
  label = 'Databricks App'
  private async call<T>(path: string, init?: RequestInit): Promise<T> {
    const r = await fetch(path, { headers: { 'content-type': 'application/json' }, ...init })
    if (!r.ok) {
      let msg = `${r.status}`
      try { msg = (await r.json()).detail ?? msg } catch { /* keep status */ }
      throw new Error(msg)
    }
    return r.json()
  }
  state() { return this.call<State>('api/state') }
  act(a: Action) { return this.call<ActResult>('api/act', { method: 'POST', body: JSON.stringify(a) }) }
  restart() { return this.call<State>('api/new', { method: 'POST' }) }
}

export async function connect(onProgress: (msg: string) => void): Promise<Transport> {
  if (__DEMO__) {
    const { PyodideTransport } = await import('./pyodide')
    return PyodideTransport.start(onProgress)
  }
  return new Http()
}
