// Runs the real Python engine in the browser. By default Pyodide comes from its official CDN;
// the demo-local build self-hosts it under ./pyodide/ (see public-demo/README.txt).
import type { Action, ActResult, State, Transport } from './api'

const sources = import.meta.glob('../../imperium/**/*.py', { query: '?raw', import: 'default', eager: true }) as Record<string, string>
import world from '../../worlds/rome_27bc.yaml?raw'

const CDN = 'https://cdn.jsdelivr.net/pyodide/v0.27.7/full/'

const BOOT = `
import json, sys
sys.path.insert(0, '/home/pyodide')
from imperium.api import Session
from imperium.world import load_config, build_mock

def _new():
    cfg = load_config('/home/pyodide/worlds/rome_27bc.yaml')
    return Session(cfg, build_mock(cfg))

S = _new()

def state():
    return json.dumps({"user": "you", "mode": "demo", **S.state()})

def act(payload):
    out = S.act(json.loads(payload))
    out["state"].update({"user": "you", "mode": "demo"})
    return json.dumps(out)

def restart():
    global S
    S = _new()
    return state()
`

type Py = { runPython(code: string): unknown; globals: { get(name: string): (...a: unknown[]) => string }
  loadPackage(p: string[]): Promise<void>; FS: { mkdirTree(p: string): void; writeFile(p: string, d: string): void } }

export class PyodideTransport implements Transport {
  label = 'In-browser demo'
  private constructor(private py: Py) {}

  static async start(onProgress: (msg: string) => void): Promise<PyodideTransport> {
    const configured = import.meta.env.VITE_PYODIDE_BASE as string | undefined
    const base = configured ? new URL(configured, document.baseURI).href : CDN
    onProgress('Loading Python')
    const mod = await import(/* @vite-ignore */ `${base}pyodide.mjs`)
    const py: Py = await mod.loadPyodide({ indexURL: base })
    onProgress('Loading SQLite and YAML')
    await py.loadPackage(configured
      ? [`${base}sqlite3-1.0.0-cp312-cp312-pyodide_2024_0_wasm32.whl`,
         `${base}pyyaml-6.0.2-cp312-cp312-pyodide_2024_0_wasm32.whl`]
      : ['sqlite3', 'pyyaml'])
    onProgress('Building Rome')
    for (const [path, text] of Object.entries(sources)) {
      const rel = path.replace(/^(\.\.\/)+/, '')
      const dest = `/home/pyodide/${rel}`
      py.FS.mkdirTree(dest.slice(0, dest.lastIndexOf('/')))
      py.FS.writeFile(dest, text)
    }
    py.FS.mkdirTree('/home/pyodide/worlds')
    py.FS.writeFile('/home/pyodide/worlds/rome_27bc.yaml', world)
    py.runPython(BOOT)
    return new PyodideTransport(py)
  }

  async state(): Promise<State> { return JSON.parse(this.py.globals.get('state')()) }
  async act(a: Action): Promise<ActResult> { return JSON.parse(this.py.globals.get('act')(JSON.stringify(a))) }
  async restart(): Promise<State> { return JSON.parse(this.py.globals.get('restart')()) }
}
