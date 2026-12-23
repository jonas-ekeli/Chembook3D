// The canvas's own controls, in one row under the app bar (D180).

import {
  energyTypeName,
  type Canvas,
  type EnergyOptions,
  type EnergyType,
  type EnergyView,
  type SubInvestigation,
} from '../api'
import { openProposals, type Filters, type ViewMode } from '../canvasView'
import { Icon } from '../icons'
import { chainOf, subName } from '../subCanvas'
import { EnergyNotes } from './EnergyNotes'
import { FilterMenu } from './FilterMenu'
import { GModelBadge } from './GModelBadge'

type Props = {
  // What the controls show.
  canvas: Canvas
  subs: SubInvestigation[]
  openCanvas: string | null
  mode: ViewMode
  filters: Filters
  energyOptions: EnergyOptions | null
  levelOption: EnergyOptions['levels'][number] | null
  levelKey: string | null
  shownType: EnergyType
  shownView: EnergyView | null
  withBsse: boolean
  edgeEnergies: boolean
  drawerOpen: boolean

  // What they run.
  setCanvasId: (id: string | null) => void
  chooseMode: (mode: ViewMode) => void
  setFilters: (filters: Filters) => void
  setEnergyLevel: (level: string) => void
  setEnergyType: (type: EnergyType) => void
  setWithBsse: (withBsse: boolean) => void
  setEdgeEnergies: (edgeEnergies: boolean) => void
  /** The ref of the place the canvas draws Fit and Export into. */
  setCanvasTools: (tools: HTMLDivElement | null) => void
  setDrawerOpen: (open: boolean) => void
}

export function CanvasBar({
  canvas, subs, openCanvas, mode, filters, energyOptions, levelOption, levelKey, shownType, shownView, withBsse,
  edgeEnergies, drawerOpen, setCanvasId, chooseMode, setFilters, setEnergyLevel, setEnergyType, setWithBsse,
  setEdgeEnergies, setCanvasTools, setDrawerOpen,
}: Props) {
  return (
    // D180: the canvas's own controls, in one row under the app bar.
    <div className="canvasbar">
      {openCanvas !== null && (
        // D193: where the open canvas is; each part opens that canvas.
        <>
          <nav className="crumbs" aria-label="Canvas">
            <button className="quiet" onClick={() => setCanvasId(null)}>
              Main canvas
            </button>
            {chainOf(subs, openCanvas).map((b) => (
              <span key={b.id} className="crumb">
                <Icon name="chevronright" />
                <button
                  className="quiet"
                  aria-current={b.id === openCanvas ? 'location' : undefined}
                  onClick={() => setCanvasId(b.id)}
                >
                  {subName(b)}
                </button>
              </span>
            ))}
          </nav>
          <span className="vsep" />
        </>
      )}
      <div className="segmented" role="group" aria-label="Node view">
        <button aria-pressed={mode === 'compact'} onClick={() => chooseMode('compact')}>
          Compact
        </button>
        <button aria-pressed={mode === 'energy'} onClick={() => chooseMode('energy')}>
          Energy
        </button>
        <button aria-pressed={mode === 'structure'} onClick={() => chooseMode('structure')}>
          Structure
        </button>
      </div>
      <FilterMenu canvas={canvas} filters={filters} onChange={setFilters} />
      {(openProposals(canvas) > 0 || filters.review) && (
        <button
          className="quiet"
          aria-pressed={!!filters.review}
          title="Show only the edges Claude proposed that you have not accepted yet, and their nodes (D264)"
          onClick={() => setFilters({ ...filters, review: !filters.review })}
        >
          To review ({openProposals(canvas)})
        </button>
      )}
      <span className="vsep" />
      <div className="energy-select" role="group" aria-label="Energy view">
        <span className="lbl">Energies</span>
        <select
          aria-label="Level of theory"
          value={levelKey ?? ''}
          disabled={!levelOption}
          onChange={(event) => setEnergyLevel(event.target.value)}
        >
          {!levelOption && <option value="">No energies yet</option>}
          {energyOptions?.levels.map((l) => (
            <option key={l.key} value={l.key}>
              {l.label}
            </option>
          ))}
        </select>
        <select
          aria-label="Energy type"
          value={shownType}
          disabled={!levelOption}
          onChange={(event) => setEnergyType(event.target.value as EnergyType)}
        >
          {(levelOption?.types ?? []).map((t) => (
            <option key={t} value={t}>
              {energyTypeName(
                t,
                energyOptions?.temperature,
                energyOptions?.cutoff,
                energyOptions?.standard_state,
                levelOption?.job_temperatures,
              )}
            </option>
          ))}
        </select>
        {shownType === 'G' && <GModelBadge models={levelOption?.g_models} />}
        {energyOptions?.standard_state === '1 M' && (shownType === 'G' || shownType === 'G_qh') && (
          <span
            className="badge"
            title="Free energies are at the 1 M standard state: each node and free species includes RT ln(V_m / 1 L mol⁻¹) (Settings)"
          >
            1 M
          </span>
        )}
        {levelOption?.bsse && (
          <label
            className="check"
            title="Add the BSSE of each node's counterpoise job at this level (the counterpoise correction, D161). Nodes without one are unchanged."
          >
            <input type="checkbox" checked={withBsse} onChange={(event) => setWithBsse(event.target.checked)} />
            <span>With BSSE</span>
          </label>
        )}
        {/* D160: W-TEMP and W-STDSTATE of the values shown */}
        <EnergyNotes notes={shownView?.notes} badges />
        <label className="check" title="Show ΔX on the arrows between nodes (FR-CAN-03)">
          <input
            type="checkbox"
            checked={edgeEnergies}
            onChange={(event) => setEdgeEnergies(event.target.checked)}
          />
          <span>Show on arrows</span>
        </label>
      </div>
      <span className="spacer" />
      {/* Fit and Export: drawn here by the canvas (CanvasPane's tools) */}
      <div className="canvasbar-tools" ref={setCanvasTools} />
      <span className="vsep" />
      <button className="quiet" aria-pressed={drawerOpen} onClick={() => setDrawerOpen(!drawerOpen)}>
        <Icon name="bottompanel" />
        <span className="tb-label">Profile and table</span>
      </button>
    </div>
  )
}
