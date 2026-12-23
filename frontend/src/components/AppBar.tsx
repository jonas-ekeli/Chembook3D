// D180: the app bar of an open investigation.

import type { Investigation, RemoteStatus, ScanEditorTarget, SyncStatus } from '../api'
import { MAC, PALETTE_KEY } from '../commands'
import type { Show } from '../dialogs'
import { HPC, hpcLabel } from '../hpc'
import { Icon } from '../icons'
import { Menu, type MenuItem } from './MoreMenu'
import type { SideTab } from './SidePanel'
import { SyncChip } from './SyncDialogs'

type Props = {
  // What the bar shows.
  investigation: Investigation
  view: 'canvas' | 'history' | 'analyses'
  menuItems: MenuItem[]
  runningLocal: number
  sideTab: SideTab | null
  remote: RemoteStatus | null
  sync: SyncStatus | null
  syncing: boolean

  // What it runs.
  show: Show
  setView: (view: 'canvas' | 'history' | 'analyses') => void
  openScanEditor: (targets: ScanEditorTarget[]) => void
  setSideTab: (tab: SideTab | null) => void
  syncNow: () => void
  openSettings: () => void
}

export function AppBar({
  investigation, view, menuItems, runningLocal, sideTab, remote, sync, syncing, show, setView, openScanEditor,
  setSideTab, syncNow, openSettings,
}: Props) {
  return (
    /* D180 (UI2): one app bar. The investigation's commands are in the menu on its name;
        the view tabs; then tools, the side-panel toggles, the sync chip and Settings. */
    <header className="topbar appbar">
      <strong className="brand">
        <Icon name="hexagon" />
        Chembook3D
      </strong>
      <Menu
        label="Investigation"
        heading={investigation.name}
        className="investigation-menu"
        buttonClass="investigation"
        buttonLabel={`${investigation.name}, investigation menu`}
        title={investigation.folder}
        items={menuItems}
      >
        <span className="investigation-name">{investigation.name}</span>
        <Icon name="chevron" />
      </Menu>
      <span className="vsep" />
      <nav className="tabs" aria-label="Views">
        <button aria-pressed={view === 'canvas'} onClick={() => setView('canvas')}>
          Canvas
        </button>
        <button aria-pressed={view === 'history'} onClick={() => setView('history')}>
          History
        </button>
        <button
          aria-pressed={view === 'analyses'}
          title="Selectivities, turnovers and conformer equilibria"
          onClick={() => setView('analyses')}
        >
          Analyses
        </button>
      </nav>
      {/* D184: the command palette, also opened by Ctrl K (⌘ K). Its name is its visible
          label, "Search…" (WCAG 2.5.3); the title describes it and aria-keyshortcuts
          gives the key, so the key's own text is left out of the name. */}
      <button
        className="command-search"
        onClick={() => show('palette', true)}
        title={`Search nodes, branches, steps and commands (${PALETTE_KEY})`}
        aria-keyshortcuts={MAC ? 'Meta+K' : 'Control+K'}
      >
        <Icon name="search" />
        <span className="tb-label">Search…</span>
        <kbd aria-hidden="true">{PALETTE_KEY}</kbd>
      </button>
      <span className="spacer" />
      <button
        className="quiet"
        onClick={() => openScanEditor([])}
        title="Put several scans together into one path, without importing them (D135)"
      >
        <Icon name="wave" />
        <span className="tb-label">Scan editor</span>
      </button>
      {!investigation.playground && (
        <button
          className="quiet"
          onClick={() => show('jobs', true)}
          title="Calculations handed to Claude Code cloud sessions (D93, D115)"
        >
          <Icon name="cloud" />
          <span className="tb-label">Cloud jobs</span>
        </button>
      )}
      <button
        className="quiet"
        onClick={() => show('localJobs', true)}
        title="Calculations run on this computer, such as Refine geometry (D213)"
      >
        <Icon name="flask" />
        <span className="tb-label">{runningLocal ? `Local jobs · ${runningLocal} running` : 'Local jobs'}</span>
      </button>
      <span className="vsep" />
      <button
        className="quiet"
        aria-pressed={sideTab === 'claude'}
        onClick={() => setSideTab(sideTab === 'claude' ? null : 'claude')}
        title="Claude Code in a panel beside the notebook (D92)"
      >
        <Icon name="spark" />
        <span className="tb-label">Claude</span>
      </button>
      {remote?.enabled && (
        <button
          className="quiet"
          aria-pressed={sideTab !== null && sideTab !== 'claude'}
          onClick={() => {
            const first = remote.servers.find((s) => s.connected)
            setSideTab(sideTab !== null && sideTab !== 'claude' ? null : (first?.id ?? HPC))
          }}
          title="Log in to a cluster such as Saga: a terminal there, with files to and from its current directory (D122, D127)"
        >
          <Icon name="terminal" />
          <span className="tb-label">{hpcLabel(remote.servers)}</span>
        </button>
      )}
      <span className="vsep" />
      {!investigation.playground && (
        <SyncChip
          linked={investigation.linked}
          status={sync}
          busy={syncing}
          onSync={syncNow}
          onLink={() => show('linking', true)}
        />
      )}
      <button className="quiet icon-only" aria-label="Settings" title="Settings" onClick={() => openSettings()}>
        <Icon name="sliders" />
      </button>
    </header>
  )
}
