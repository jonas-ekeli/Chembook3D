# Chembook3D code map

Where each feature lives: files, records, routes, MCP tools and the decisions behind them. One section per feature; list them with `grep -n "^## " docs/code-map.md` and read only the sections a task touches. When a change adds, renames or moves something a section names, update that section in the same pull request.

## Packages and shared helpers

- Layout of `src/chembook3d/` and `frontend/`: CLAUDE.md; processes and the import pipeline: `docs/architecture.md`.
- `services/records.py` `unique_name`: the name check of selectivities, turnovers, equilibria, alignment sets and steric profiles. Energy profiles have their own rule (D190).
- Refusals (D329): a rule broken raises a subclass of `services/records.py` `RecordError`, which `app.py` answers with 422 and its text (`RecordNotFound`: 404), so a route needs no `try` for it. Catch it in a route only to give another status or a structured `detail`, or where the route's function is also called directly by code that catches `HTTPException` (`import_node_result` in `api/hpc_jobs.py`, `_inspected` in `api/server_files.py`). `local_jobs.JobNotFound` is a 404 only through `api/local.py` `_refused`. `records.finite` is the check for a usable number.
- `api/` holds the HTTP routes, one module per feature (about 30). `api/routes.py` holds investigations, imports, nodes, settings, custom bases and sync.
- Frontend helpers, used instead of local copies:
  - `src/util.ts` `errorText`: a caught error as shown text; `{ blockers: true }` shows an ApiError's `blockers` instead. `download` (a URL) and `downloadBlob` (a Blob).
  - `src/names.ts` `nodeName`: a label, else "Untitled node".
  - `src/api.ts` `ApiError`: the message shown for a refusal (`errorMessage`: the backend's text, else the fields a validation error names, else a plain sentence for a crash).
  - `src/api.ts` `request` for JSON and `requestBlob` for a file fetched as a blob.
  - `src/api.ts` `displayUnit(settings)`: the display unit and its hartree factor (P17), kcal/mol before the settings load. Use it (or `energyFactor`, `convertEnergy`) rather than reading `energy_factors` directly: an unknown unit throws instead of showing hartree under another unit's label.

## Look of the interface (D174, D185)

- Every colour in `frontend/src/index.css` is a token on `:root` named for its use. Code that paints outside CSS reads one with `colourToken` in `util.ts`. Add or reuse a token, never a colour literal.
- Buttons and fields follow one system there: `--ctl-h`, primary / normal / `quiet` / `danger`, the `--focus` ring.
- `src/icons.tsx` holds the inline SVG icons (`<Icon name=… />`, Lucide shapes).
- Dark theme (D185): `theme.ts` (`setTheme`, `useTheme`; the app setting `theme`, mirrored in localStorage as `THEME_KEY`). The read-only copy and exported figures stay light.

## Investigation folder, records and migrations

- `src/chembook3d/investigation.py`: the investigation folder: database, `files/`, lock file, migrations with backup, clean-up of copies left by an interrupted import.
- One-off repairs of records an earlier version got wrong: `services/repairs.py`, run once per investigation when it is opened and remembered in `InvestigationInfo.repairs`. Before they run, `investigation._run_repairs` backs the database up (`_back_up_for_repairs`, one `repair-<set>` copy per set of pending repairs, D248) unless the migration just did.
- `services/level_repair.py` is the repair `level_names` (D327): levels read wrongly before, judged per calculation by its own route against `parsed_level`; levels set by hand stay. Geometry levels, set-aside marks (D262d, also in the merge's entry) and saved keys (D251) follow. One history entry, record type `levels`.
- `investigation.py` refuses a database from a newer app (`InvestigationTooNew`) and, on request, asks before upgrading (`NeedsUpgrade`).
- A folder named in a request goes through `api/routes.py` `folder_path` (whole paths only); `_not_possible` words what the system refused, and `investigation.InvestigationDamaged` (raised by `open_investigation`) a database SQLite cannot read, with the newest backup (D329).
- Records in `models.py`, Alembic revisions in `migrations/`, rules in `services/`.
- Normal modes (D247): `models.NormalModes`, one row per frequency job, zlib-compressed JSON (`pack_modes`, `unpack_modes`); `CalculationResult.normal_modes` reads and writes it, in the frame of the calculation's geometry (D325; the repair `mode_frames` turned those stored before). `_migrate` ends with `_give_back_space` (VACUUM when a quarter of the file is free).
- Who owns the open folder (lock, `_OwnedSession`): see "Notebook identity and ownership".
- A new, empty database gets its schema from the models in one commit and is stamped at the latest revision (`_create_schema`); only an existing one runs the migrations (`_migrate`, after its backup). `tests/test_migrations.py` checks that both give the same schema, so a migration that adds a column with a server default needs the same `server_default` on the model.
- `_migrate` runs every pending revision and the foreign key check in one transaction (an explicit `BEGIN`, since Python's sqlite3 module would commit each DDL statement on its own), so a failed upgrade leaves the database exactly as its backup. `tests/test_migrations.py` seeds a row in every table at every revision and upgrades it, checks that a failed upgrade changes no byte, and walks every `downgrade()` back to the base and up again. A downgrade drops a foreign key by name only when the model names it too (a database created from the models has the others unnamed); dropping the column drops its key.
- In `api/routes.py`, create, open, clone and close each take a number when they start (`_begin_switch`). One that finishes after a later one started was overtaken: it closes its own investigation again and answers 409 `superseded` (`_set_open`, `tests/test_overtaken_switch.py`).
- `CHEMBOOK3D_SLOW_REQUESTS` (seconds; CI sets 2) makes `app.SlowRequests` print every request that took longer, long polls left out.
- Changes at the same time (D324): a route that checks records and then changes them takes `api/routes.py` `ChangeSession` (or `ChangeTurn` when it opens its own session) instead of `DbSession`: one at a time, on `Investigation.changing`, until the commit. Not for routes that only compute, or that wait for a server or program. `investigation._make_engine` sets how long a connection waits for a writer (`BUSY_TIMEOUT`, short on the event loop); `app.py` answers 503 `BUSY` after that. `after_commit` runs an action once a request's transaction has committed.
- `settings.py` `update(change)` is the only way to change the app's settings: load, change and save under one lock (D324d).

## Playgrounds (D235, A165–A170, D236, A171)

- A playground is an investigation folder at `<original>/playgrounds/<name>/` with `playground/base.sqlite`, the original's database as it was, never written (the base of the merge to come). `InvestigationInfo.uuid` is every investigation's own id; `playground_of`, `playground_original` (`../..`), `playground_name`, `playground_created_at`, `playground_history_id` (the original's last history entry then) and `playground_merged_at` are set only in a playground (migration 0032).
- `src/chembook3d/playgrounds.py`: `make` (SQLite online backup into the base, then a copy of it as the playground's database; other files hard-linked or copied, `LEFT_OUT` not copied; made under `.making-…`, then renamed), `describe` (the band's facts, read through the playground's session and the original's database read-only), `rows` (the start page's list, read with `sqlite3` in read-only mode, never opening an investigation), `folder_name` (Windows-safe folder names), `next_name`, `check`, `discard_preview` (size, and what discarding frees: files with one link) and `discard` (refused while another app owns it; `send2trash`, or the folder named by `CHEMBOOK3D_TRASH_DIR` in the UI tests).
- Routes `api/playgrounds.py`: `GET /api/playgrounds` (by recent folder) and `POST /api/playgrounds`, which opens the original with `routes.open_pulled` (pull, upgrade and lock answers as Open), makes the copy, closes it with `close_and_push` and opens the playground through `_set_open`; with `alone` (the app's page only) it then turns Work on its own on there without a backup. `GET /api/playgrounds/discard-preview` and `POST /api/playgrounds/discard` (the app's page only; closes the playground first when it is open). All are identity-discovery routes (`live.IDENTITY_DISCOVERY`) and in `test_mcp.py`'s NOT_OFFERED (Q69).
- Merge (D235h, FR-INV-06): `src/chembook3d/services/playground_merge.py`. `playground` (refusals: not a playground, merged already, original missing or another investigation), `review` and `merge` (`dry_run` for the preview). The three versions are read whole with Core (`read_rows`): the base from a migrated copy in a temporary folder, the playground under `acquire_ownership`, the original through its session. `KINDS` lists the units (one per top-level record, owned rows as pseudo-fields; `custom_*` matched by name; thermochemistry; one positions change per canvas; one `reported` change per reported energy of a node both sides have, A250, whose rules are in `services/reported_merge.py`); `_classify` (base compared with each side as its own removals left it, `_Index.value(gone)`), `_requirements` (`requires` from foreign keys and JSON ids; removals bring their cascaded removals and are `blocked` by what the original added since), `_moves` (D321: a removal also requires the changes that moved rows off the record), `_sections`. `_Writer` applies with `PRAGMA defer_foreign_keys`, first pointing changed records at their new owners (`move`) and then writing each change (`apply`; `moved` for an owned row that changed owner), remapping equal levels and bringing source files (folders hard-linked after the foreign key check) and note pictures; `_apply` writes the "playground"/"merge" history entry first (undo data from a before/after diff of every table), copies the playground's entries with `history.merge_entry_id` (migration 0033; `_copy_history` renumbers what names an entry and brings a node merge's entry with the merged node's removal), refuses when a record would be lost (`_lost`), then `_mark_merged`. Backup: `autonomy.backup_database(folder, label="merge")`. Routes in `api/playgrounds.py`: `POST /api/playgrounds/merge/start` (an identity-discovery route; opens the original as Open does), `GET /api/playgrounds/merge/review`, `POST /api/playgrounds/merge/preview` (quiet) and `POST /api/playgrounds/merge`. Read-only (Q64): `Investigation.read_only` (set in `open_investigation`, with `PRAGMA query_only` on every connection), `InvestigationOut.read_only`, `live.READ_ONLY_TAKES` and `ChangeTracker` refuse the rest with 409, `view-state` saves nothing, `set_autonomy` refuses turning on. Frontend: `MergePlaygroundDialog` in `components/Playgrounds.tsx` (Merge… in the band and on a playground's start-page row, `App.tsx` `startMerge`/`merged`), the tick rules in `frontend/src/mergeTicks.ts` (`setTick`, `pick`, `unpicked`). Tests: `tests/test_playground_merge.py` (T-OPS-13..15, T-OPS-21), `frontend/tests/merge-ticks.test.mjs`, `e2e/playgrounds.spec.ts` (T-UI-102).
- Undo of a merge (D235j, FR-INV-07, A170): `src/chembook3d/services/playground_merge_undo.py`. `undo(investigation, entry_id, dry_run)` reads the merge entry's `old_value` (`_undo_data` in `playground_merge.py`: `inserted`, `inserted_rows`, `updated`, `updated_to`, `deleted`, `linked_files`; entries without `inserted_rows`/`updated_to` are judged by the history since, `_Later`), plans it (`plan`: removals blocked by later changes or uses, `_uses`; columns changed again kept; owned rows as one field, `_owned_rows`; bring-backs checked for clashes, `_fits`), writes it with `PRAGMA defer_foreign_keys` and checks it (`_broken`, `_untouched`: nothing else removed or changed), backs up first (`backup_database(label="undo-merge")`), adds one `undo_merge` entry, removes linked `files/<id>/` folders nothing uses, and clears the playground's `playground_merged_at` (`_clear_merged`). `undo_kinds` gives `HistoryOut.undo` "merge" (`routes._history_list`). Routes in `api/playgrounds.py`: `GET` (preview) and `POST /api/playgrounds/merge/{entry_id}/undo` (the app's page only). Frontend: `UndoMergeDialog` in `components/Playgrounds.tsx`, opened from Undo merge on the history line (`HistoryList.tsx` `describeMerge`, `App.tsx` `mergeUndone`). Tests: `tests/test_playground_merge_undo.py` (T-OPS-16, T-OPS-17), `e2e/playgrounds.spec.ts` (T-UI-103).
- Made its own investigation (D236, FR-INV-09, A171): `playgrounds.py` `detach_preview` (the dialog's defaults), `detach_target` (refusals for the folder picked) and `detach` (refused while open elsewhere or `local_jobs.busy`; `_rename` to `.detaching-…` next to the target, or `_copy_across` when the rename is across disks, `_other_disk`; `_unlink` clears the playground fields, saves the name and adds the "playground"/"detach" history entry; then renamed to the target, `playground/` removed, and after a copy `_remove_old` sends the old folder to the recycle bin). Routes in `api/playgrounds.py`: `GET /api/playgrounds/detach-preview` and `POST /api/playgrounds/detach` (the app's page only; closes the playground first when open, turning Work on its own off, and opens it again when the move is refused; identity-discovery routes). Frontend: `DetachPlaygroundDialog` in `components/Playgrounds.tsx` (the `FolderPicker` in create mode, with `initialPath`, `nameLabel`, `busy` and its explanation as children), Make its own investigation… in `PlaygroundBand` and `StartPage.tsx` `PlaygroundRowItem`, `App.tsx` `detached`; `HistoryList.tsx` `describeMerge` names the "detach" entry. Tests: `tests/test_playground_detach.py` (T-OPS-18), `e2e/playgrounds.spec.ts` (T-UI-104).
- Saga jobs on merge and undo (D311): `src/chembook3d/saga_carry.py` moves a playground's Saga files (`saga/<attempt>.json`, `saga/requests/<id>.json`, D320a) to its original's `saga/` on merge and back on undo, rewriting `investigation_id` and `carried_from`. The merge dialog's "Saga jobs" part (`components/Playgrounds.tsx`, `MergePlaygroundDialog`) lists `review.saga_jobs` with moves or stays, decided live by `sagaMoves` in `mergeTicks.ts` from the ticks and the preview's `brought`, warns for an unfinished job that stays, and shows `result.saga_jobs.notice` in App's merge notice; `UndoMergeDialog` says how many jobs (`saga_back`) move back. Test: `frontend/tests/merge-ticks.test.mjs`.
- Saga jobs on detach and discard (D311c, D311d): `playgrounds.detach` takes `saga_carry.everything` before the move, keeps it in the "detach" history entry (`saga_jobs`); the folder is renamed whole, so its `saga/` goes with it and nothing is carried (D320a; `saga_carry.migrate` still finishes a detach an older build cut short). `detach_preview.saga_jobs` counts them for `DetachPlaygroundDialog`. `discard`/`discard_preview` refuse while `saga_carry.unfinished` lists a job (`refuse_saga_running`; preview `saga_running`, `refused`), and `DiscardPlaygroundDialog` shows why with Discard off. Tests: `tests/test_playground_detach.py`, `tests/test_playgrounds.py`.
- Claude (D235i): `api/claude.py` `set_autonomy` passes `backup=False` in a playground (`autonomy.Autonomy.turn_on`); the panel launch passes `claude_panel.Playground` to `prepare`, which adds `PLAYGROUND_GUIDE` to the panel's CLAUDE.md.
- `routes._investigation_out` adds `playground` (`PlaygroundOut`); `Investigation.name` is "Name (Playground name)" in a playground; `routes._remember` keeps a playground off the recent list and its original on it (`settings.keep_recent`); `/sync/link` refuses a playground. `sync.IGNORED` and `sync._owned`'s local exclusions have `playgrounds/`.
- Frontend: `components/Playgrounds.tsx` (`NewPlaygroundDialog`, `PlaygroundBand` with Open original and Discard…, `DiscardPlaygroundDialog`), the rows and their menus in `StartPage.tsx` (`PlaygroundRowItem`), `App.tsx` `makePlayground` (lock and upgrade prompts answered through `LockPrompt.again`; `alone` for Claude) and `discarded`, Sync and Cloud jobs hidden in `components/AppBar.tsx` when `investigation.playground` is set. "Make a playground first" is `ClaudePanel.tsx`'s `AutonomyDialog` `onPlaygroundFirst`, passed down through `SidePanel`. `util.ts` `relativeTime`, `nextPlaygroundName`, `byteSize`.
- Tests: `tests/test_playgrounds.py` (T-OPS-08, T-OPS-09, T-OPS-11, T-OPS-12), `tests/portability.py` (T-OPS-10), `e2e/playgrounds.spec.ts` (T-UI-100, T-UI-101).

## Notebook identity and ownership (F02)

### One app owns a folder

- `acquire_ownership` retains an OS lock on the persistent `.chembook3d.owner` sidecar before any migration, cleanup or repair. `InvestigationOwnership.operation` serializes sync and close within the app. The JSON `.chembook3d.lock` marker identifies its owner.
- Where the filesystem cannot lock at all (an error other than "held"), only the JSON marker applies, so "Open anyway" still works.
- Dead same-host markers are reclaimed. Force may override an unheld marker from another host, but never a held OS lock (`can_force: false`). Only the matching token removes its marker.
- Sessions from an investigation use `_OwnedSession`: a thread-independent admission counter that drains checked-out sessions before disposal or database replacement and rejects new sessions once closing starts. A closed SQLAlchemy session and an old investigation's session factory cannot reconnect; reopening acquires a new ownership token. This also permits FastAPI dependency teardown on a different worker thread.
- Git sync: `sync.py`'s `pull`, `push`, `link` and `resolve` services retain investigation ownership for the whole operation; replacing a database requires a closed database under that lease. Routes in `api/routes.py` retain the same ownership across pull→open, close→push and close→resolve. The persistent owner sidecar is ignored in new links and locally excluded before syncing older linked folders.
- `app.py` maps an investigation/session lease refusal during close to a controlled HTTP 409.

### Each request names its tab's notebook

- `frontend/src/api.ts`'s `setInvestigationIdentity` binds JSON/blob requests to the displayed folder with the URI-encoded `X-Chembook-Investigation` header (empty means no notebook) and drops responses from earlier identity generations.
- `api/identity.py` `check_investigation_identity` binds a request to its tab's investigation: it checks the header against the captured active investigation and refuses a mismatch with 409. `api/live.py` checks before dispatch, and `api/routes.py` checks again at investigation/settings/close capture.
- Missing headers retain legacy/MCP compatibility. Discovery, folder browsing and explicit open/create/clone/targeted sync-resolution requests are exempt. The computer-wide `/remote` status read is also unscoped so it can load before the notebook identity is established.
- Close retains its captured request target and can return its sync outcome after live reports no open notebook.
- `GET /api/live` also accepts the displayed folder as `expected_investigation` (empty for the start page). Identity differences wake the poll independently of the change counter, including a same-tab close whose push is still pending. Legacy polls detect identity changes during their wait too.
- For browser downloads, custom-basis copy and note images, `api.ts`'s `investigationUrl` puts the rendered folder in `expected_investigation`. The backend accepts this query fallback when the header is absent (headers take precedence, each value is decoded once). Legacy clients with neither remain supported.

### The page follows it

- `frontend/src/live.ts` polls from the start page too and reconciles `live.investigation` before records reload. `App.tsx` uses `opened`/`closed` for both explicit and live changes.
- `App.tsx`'s `resetInvestigation` invalidates pending record/view responses and queued view saves, clears notebook-specific UI, and then starts the same restore flow for explicit opening and live switches. Reopening the displayed folder keeps its selection and view. Each queued view save checks its captured identity generation before sending; the HTTP identity check also refuses an A save delayed until B is open.
- `EnergyDrawer.tsx` stores profiles, table and computation errors together with the exact `ProfileRequest` and record refresh key (INV-5). Only a result for the same request is drawn, and only the matching refresh can be exported. A new request shows a loading state. A refresh of the same request (a record changed) keeps the last result drawn, with exports held until it arrives. Failures cannot expose earlier numbers, and a successful fetch clears an earlier drawer error. A delayed CSV download checks its initiating result key again before downloading. A CSV failure preserves the matching displayed scientific result.
- The drawer's serial profile writes use `api.ts`'s `captureInvestigation` guard: closing the drawer within the same investigation still finishes saving, while a queued write from an earlier investigation never dispatches using the new identity.

### Tests

- `tests/test_ownership.py` and `ownership_worker.py` exercise contention, crash recovery and sync lifecycle with real subprocesses. `tests/test_ownership.py` also checks actual local Git reset and backup preservation while a second process tries to open.
- `tests/test_live.py`: direct ASGI identity regressions that need no event loop, and the registered 409 exception handler through ASGI without a socket pair.
- `energy-request.spec.ts` delays/refuses all five scientific choices (type, level, reference, pathways, BSSE) and reverses profile/table/CSV completion.
- `investigation-identity.spec.ts` covers two tabs opening/switching/closing, an initially idle start page, stale responses/view writes, reload and a delayed close outcome.
- `frontend/tests/api-identity.test.mjs` exercises the real API client with deferred fetch bodies and no installed frontend dependencies.
- The other `frontend/tests/*.test.mjs` test the frontend's pure modules (`chem.ts`, `tidy.ts`, `labelLayout.ts`, `profileAxis.ts`, `snapshot/data.ts`, `util.ts`, the energy helpers in `api.ts`). Node loads the `.ts` files itself; `tests/resolve-ts.mjs` only adds the `.ts` extension the app's imports leave out. A module Node cannot load (React, CSS, `.tsx`) is not imported: its pure part is moved into a `.ts` module, as `profileAxis.ts` was. `npm run test:coverage` (what CI runs) adds Node's coverage of `src/`.

## Output parsers and importing a file (D61, D64)

- `src/chembook3d/parsers/`: output parsers, one `ParsedStep` per job step (`common.py`), all our own code, not cclib.
  - `gaussian.py`, `orca.py`, `xtb.py`, each with a `_StepReader` that reads one job step line by line; `crest.py` reads a conformer ensemble.
  - Gaussian routes (D327): `split_route_words`, `_method_and_basis`, `_beside` (method and basis as separate words), `_solvation` (all SCRF words together, solvents with commas, `Solvent=Generic` with its dielectric constant from the output). `Route.excited`: the job follows an excited state, its energy is the last printed total TD energy; `Route.vertical`: excitations at the ground state's energy.
  - ORCA keywords (D327): `SETTINGS`, `_GRID` and `_hamiltonian` separate settings and relativistic keywords from the method; `relativistic_block` reads `%rel` from the echoed input.
  - `common.is_atom`: a single atom has no frequencies to miss (no W-PARSE).
  - `ParsedStep.normal_modes` are in the frame of `final_geometry`: `gaussian._turn_modes` turns Gaussian's from the standard orientation onto it with `services/geometry.py` `turned` (D325), and `printed_modes` keeps them as printed, for `remote/saga_verify.py`, whose structure is the standard orientation too. A mode set beside another structure of the same atoms (a node's coordinates, `scan_path.imaginary_mode`) goes through `turned`.
  - `cml.py` reads ioChem-BD's CML of a Gaussian output as `gaussian.py` reads the log (D186): one step per `cc:job`, route through `gaussian.parse_route`, basis via `gaussian._element_basis`; only the first and final structures, no correlated totals. Fixtures in `tests/fixtures/iochem/`, CC BY 4.0.
- `services/imports.py` detects which one a file is, stages it, plans which steps attach to which node (preview) and commits. A CREST ensemble imports as a group (`_plan_ensemble`, `_commit_ensemble`).
- D326: `imports.free_spot` is where a new node or group with no drop point goes (batch import starts its grid with it); App centres on it (`focusOn`; `Canvas` waits for the card, then `onFocused`). The preview's "Import onto" (`ImportDialog.chooseOnto`) sets `target_node_id` and resets the fields meant for another node. `plan.blockers` show in `Modal`'s `note`. `_stored_name` caps the copy's name.
- Copies of imported files go to `files/<source-file-id>/<name>`; the stored path uses `/`.
- A step whose (file checksum, step number) is already on the target node or a node derived from it is not written again: `_held_steps`, `StepPlan.already`, warning `ALREADY` (D304); the step shows as "preview".
- Steps that only prepare a later optimization of the file (SCF guess, single point, stability check, frequency job at its start geometry) stay in the preview: `imports.setup_steps`, `StepPlan.prepares`, warning `SETUP` (D307); a Saga node import lists them in `steps_left_out` (`hpc_jobs._whole_file`). Repair `setup_steps` removes those an older version attached and, for a Saga parent cut short before D305, imports its left-out constrained optimization and frequency job beside the node (`repairs._finish_saga_parent`).
- `services/levels.py`: levels of theory and the named custom basis sets and dispersions.
  `levels.method_of(program, route, multiplicity)` is the one place that composes a level's method (import, repair, scan editor); `Route.with_state` puts the state (`TD-`, `TDA-`, `TD(ROOT=2)-`) in front for a job on an excited state's surface (D327).
- `services/basis_sets.py` reads a saved basis set back into shells and ECP terms and writes it as a Gaussian `.gbs` file (D94; routes `/api/custom-bases`, dialog `components/BasisSets.tsx`).
- `services/warnings.py` computes W-* warnings; `units.py` holds the energy conversion factors and physical constants (R in hartree/K, k/h).

### Geometry levels (D100, D204, D253, D255)

- D255: `Calculation.geometry_source_id` stores the calculation a single point or frequency job is at (`levels.LINKED_TYPES`, `levels.linked_source`). `imports.commit` sets it (`_chosen_source` for a local job's "At the geometry of", `ImportOptions.at_calculation_id`); `energies.calculation_key` and `routes._calculation_out` read it first. A level override keeps links (`routes._follow_source`); a hand-set geometry level relinks with `levels.source_at_level`. `repairs.geometry_links` links older investigations by `levels.rule_source`. W-LINK: `warnings._link_warnings`. Nodes store no link.

- D253: `levels.Sources` is the one rule for which geometry a single point or frequency job is at (`at`, `node_source`, `source`; `add` for a file's own optimizations, `leave_out` for an undo, `geometries` for W-GEOM). `imports.plan`, `imports.commit`, `energies.calculation_key`, `levels.optimization_at`/`node_geometry_optimization`, `warnings.calculation_warnings` and `import_undo._single_points_on` all use it.
- `levels.optimization_at`: the optimization on a node that ended on a geometry. `levels.node_geometry_optimization`: the one the node's geometry came from.
- An optimization starting where the node's optimization at another level ended continues it (`imports.continued_optimization`, PRE-OPT): the node takes its result, no derived node. D305: also from a geometry the node holds beside its own (`continues_from["beside"]`, looked up with `levels.pre_optimization_at` at that start); `_beside` then ranks the file's level against `levels.node_geometry_optimization`.
- A single point's geometry level is the optimization ending on its geometry. D204: `levels.geometry_sources`; on a node without optimizations, its frequency jobs, W-FREQ-NONSTAT marking one whose check failed. D309: `levels._unheld_frequencies` leaves out one at the end of a held optimization (its `geometry_source` link, else a geometry match).

### Geometries at several levels (D246)

- `levels.method_rank`: force field < machine-learned < semi-empirical < electronic structure. `imports._beside` decides whether an optimization at a level the node lacks goes beside the node's geometry (`Plan.beside`, BESIDE, `ImportOptions.beside` from the preview's choice): from the node's geometry when it ranks lower than the node's optimization, or on a free species from elsewhere with the same atoms (`_same_molecule`).
- Steps on any of the node's optimized geometries attach to it (`other_rows` in `imports._StepsPlanner`); `warnings.calculation_warnings` gives W-GEOM only to one at none of them (D246h).
- Nothing is stored for "beside": `levels.node_line` is the chain the node's geometry came through, and `levels.continued_by` (pre-optimization) only counts optimizations on it.
- `levels.node_geometries` and `GET /api/nodes/{id}/geometries` (MCP `get_node_geometries`) list them; `local_jobs.create_single_points(geometry_of=)` runs a single point at one (`SinglePointDialog`'s "At the geometry of"). `AppDialogs.tsx`'s `nodeOrSpecies` finds a free species for the Refine and Single point dialogs.

### Dispersion IOps (D203)

- `gaussian.dispersion_iops(iops, dispersion)` keeps IOp(3/174–179) only with a dispersion model (EmpiricalDispersion or IOp(3/124)).
- Repair `dispersion_without_model` moves older levels named that way to the level without dispersion.

### Held steps (D157)

- The parsers fill `ParsedStep.constraints`: Gaussian scans, ModRedundant S/F, frozen atoms; ORCA `%geom Scan`/`Constraints`; xTB `$constrain`/`$scan`/`$fix`; never an xTB scan path or joined scan.
- Kept as `Calculation.constraints` (migration 0022, repair `constrained_steps`).
- Such an import suggests no role and warns W-CONSTRAINED. `levels.optimizations`/`is_geometry_source` leave it out of every D100 rule.

## Batch import of a folder (D97, A44)

- `services/batch_import.py` scans a folder (`scan`, staged in `Staging.batches`).
- `run` (`_BatchRun`) matches each output: final geometry, a planned node's guess by the first geometry, file name against labels with suffixes taken off and a one-for-one `_` fallback, else a new node in a grid right of the canvas. It imports the files in order through `imports.plan`/`imports.commit`, matching each against the state the files before it left. `imports.continuation_candidates` picks in one query the nodes a pre-optimization could continue, before `imports.continues` loads their calculations.
- The preview is the same run with `dry_run=True` (no copies, no settings) in a session that is always rolled back. Import runs it in the request's transaction with one `batch_import` history entry.
- Routes `/api/batch-imports` in `api/batch_imports.py`, also Claude's `import_folder`, `preview_folder_import`, `commit_folder_import` and `cancel_folder_import` (D225). `components/BatchImportDialog.tsx`, opened from the import dialog's file browser ("Import this folder…").
- A file that names no basis set (ChkBasis from another job's checkpoint, `imports.basis_not_named`) takes the batch's `missing_basis` or its row's `basis` (D104, `ImportOptions.missing_basis`). The calculation's `parsed_level` keeps the empty basis plus `basis_given`.

## Building a mechanism from a folder (D263, A184)

- `services/structure_compare.py`: structure references (`resolve`, `side`: {node_id} with its frequency job at its geometry, {calculation_id, frame, irc_end} through `irc._read_step`, {path, step, frame, irc_end} through `trajectory._read` or Inspect's reading, {xyz}; a list is a sum of species, `summed`); `same_structure` (order-independent duplicate test: the same numbering, the bound of `signature`/`lower_bound`, pairing by position `_by_position`, Match atoms only for a symmetric top); `split` (A181 with metal–hydrogen contacts always weak, A184); `compare` (formed, broken and weak bonds, RMSD, largest distance changes, the TS mode's active pairs `_active` and side `_side`, A184's check `_links`); `end_match`, A184's match of a mode-follow or IRC end, any atom order); `group` (formula, the metal-free bond print `fingerprint`, `_Molecule.same` through `_same_molecule` and the bond-count test `_could_be_same`, conformers by `same_structure`, `near_cut`, `_Molecule.mirror_of` for `mirror_image_of`).
- `services/folder_survey.py` `survey`: `batch_import.scan` into a throwaway `imports.Staging`; per file and step (levels numbered in `levels`), geometry numbers for files ending on the same structure, `starts_from`, `already_imported`, `matches_node`; `final_structures` (each file's last structure, for the mode-follow's matches).
- The import's duplicate check (FR-IMP-09) is `imports._duplicates` through `same_structure`: `renumbered` and an `atom_map`; attaching across roles is blocked (`_role_conflict`, A189: a minimum's file onto a TS node or the reverse); attaching to a renumbered duplicate sets `Plan.atom_map`, reads every step through `atom_maps.mapped_step` in `_StepsPlanner` and `_StepsWriter`, and stores the map on each calculation (D262c). W-DUP says "numbered otherwise" (`_duplicate_message`).
- `services/ts_partners.py` `find` (FR-MCP-25, A186, A187): the minima a TS links, searched from the TS: `ts_level` (the TS's geometry level, `Level`), `from_investigation` (true minima by `left_out`, free species apart for sums; `node_candidate` compares a node at its geometry at the TS's level, `levels.geometry_at_level`, and keeps the levels it holds, `held_levels`: else a conformer search's level, A194), `_tried` (the TS's atoms, or a candidate plus a free species, `structure_compare.summed`), the bond counts with the mode's active pairs free (`structure_compare._adjacency`, `_counts`, `_could_be_same`), `_mapping` (same numbering, `_by_position`, Match atoms; real bond changes only on active pairs, `_off_mode`), `_side_of` (`structure_compare._side`, a weighted vote when mixed), the TS's level first then RMSD to the TS (`other_level` only when a side has none at it), `_predicted` (each side's bonds), `_check` (A184's `compare` with the TS on the best 3 × 3 pairs, each pair matched through the TS, `_through_ts`, `compare`'s `mappings` and `atom_matching.assessed`), `_words` (`summary`, `next`). `_mapping`'s Match atoms runs with `enough` (`_matched`: stops at the first orientation keeping the bonds off the mode; `atom_matching.match` refines each grown match once). Several TSs (FR-MCP-26, A187): `all_ts`/`unlinked` (`gaps._mechanism`), `brief` (one block per TS, `_best`, `_clip`), `batch` (counts, `more` past `MAX_ANSWER`); the route's `_Partners` makes the candidates once per geometry level (`Candidate.counts` cached).
- `services/direct_links.py` `find` (FR-MCP-27, A190): steps between minima with no TS. `_items` (true minima by `ts_partners.left_out`; species: free species nodes and `small_molecule` nodes, said in `make_species`), `_joined` (units an edge, one TS or one same-atom minimum beside them joins, from `gaps._mechanism`), `_associations` (per species and larger minimum B: `_embeddings` places the species' atoms in B by their bonds, `_bonds_to_core` at most `SPECIES_BONDS`, each to a metal (A193), the core matched to A by `ts_partners._mapping` with no active pairs, core RMSD), `_same_atoms` (buckets by formula, charge, multiplicity and `structure_compare.fingerprint`; `_coordination`: real changes only at a metal, beyond the duplicate tolerance, `SAME_PER_UNIT` nearest per node), then the nearest members per pair of units, and of those the nearest per pair of molecules (`_molecules`, a grouped node its group; `other_pairs`, A193), `_entry` (confidence medium up to `MEDIUM_RMSD`; `_end` with `group_id`, `_edge` the association to propose, a grouped end its group, A194), paged at `MAX_ANSWER`. Route `GET /api/mechanism/direct-links` in `api/proposals.py`, MCP read tool `find_direct_links`.
- Mirror images (D267, FR-MCP-28): `atom_matching.stereo_flips` (stereocentres a mapping turns, like neighbours, metals and three-coordinate N aside) and `mirrored`; `same_structure`, `end_match`, `_same_molecule`, `direct_links._associations` and `_coordination` refuse a flip; `_links` drops `MIRROR_DOUBT` when no stereocentre turned and adds the D267 reason when one did; `ts_partners._placing` (own structure, else its mirror image: `mirror_images`, `mirror_of`, `other_stereoisomers`; `mirror_text`; `brief`'s verdict "mirror image"); `follow_mode.ends` `mirror_of`; `gaps._mirror_hole` and `_partner_mirrors` (kind `missing_mirror_image`, `MIRROR_FILL`); the builder's `mirror` step (`services/builder.py` `mirror`, `api/builder.py` `STEP_TOOLS`).
- `services/irc_ends.py` (FR-IMP-27, A192): an IRC end's optimization told apart by `stem` (the name up to "IRC") and `matched` (its first or final structure is the IRC direction's `last_points`); `batch_ends` within a batch, `ts_ircs` and `node_end` against IRCs the TS nodes hold (the batch import's `_BatchRun._irc_end_target`, rows matched `irc_end`, ordered after their IRC by `_order(batch, ends)`, imported with `irc_part` "end"); `end_nodes` for nodes made from one, left out for other TSs by `api/structures._Partners.irc_ends_of_others` and `follow_mode._node_candidates`; `folder_survey.Final.irc_end` for folder files (`follow_mode._own_irc_stems`). D268 (FR-IMP-28): `routed` and `plan` send a single import there too (`api/routes.py` `_plan`, `commit_import`, and the staging routes of `api/inspect.py`, `api/remote.py`, `api/server_files.py`); `ImportOptions.irc_end` false keeps it a node; `ImportDialog.tsx` shows `plan.irc_end` with "Make a new node instead".
- Mode-follow ends (FR-LOC-21, A191): `follow_mode._settle` (one match, a group's members as the group, else the nearest "and N other conformers"; `settled`), the wider `end_match(window=SOFT_RMSD)` (`_wider`): `soft` below `SOFT_MODE` when `_no_bond_change`, else `conformer` (A193), which `make_node` refuses unless `anyway`; not when the other end is that minimum (`_is_the_other_ends`, A241: `conformer_of`, a missing minimum); `_node_candidates` counts a node of no role at a TS node's structure as a TS (A193); `_verdict` keys by `_key`, medium for nearest, soft or conformer; A238: `_at_a_ts` (a converged end stands at another TS only when it duplicates it); A195: `_own_ts_files` (the folder's files that are the followed TS itself) are never `ts_matches`. A249: a node made from another TS's IRC end is marked `irc_end_of` and matches only when nothing else does (`_minima`). A194: `_node_candidates(level=)` marks `other_level` a node only at a lower `levels.method_rank` than the TS's level (`ts_partners.held_levels`), `_matches` puts those last, and an end settled on one makes the link low.
- Routes in `api/structures.py` (local page or Claude only): `GET /api/folder-survey`, `POST /api/structures/compare`, `POST /api/structures/group` (`_name_nodes`: members' node ids, `ts`, a conformer's `runs` through `node_merge.runs`, A194, and `next`, A193), `POST /api/structures/ts-partners`; MCP read tools `survey_folder`, `compare_structures`, `group_structures`, `find_ts_partners` (`mcp_tools.STRUCTURE_HELP` says what a reference is).
- Tests: `tests/test_mechanism_tools.py` (T-MCP-45 to T-MCP-49, T-IMP-81), `tests/test_ts_partners.py` (T-MCP-51, T-MCP-52), `tests/test_direct_links.py` (T-MCP-53 to T-MCP-55), `tests/test_irc.py` (T-IMP-82, T-IMP-84, T-IMP-85), `tests/test_mirror_images.py` (T-MCP-56, T-LOC-58), `tests/test_node_merge.py` (T-IMP-83), `tests/test_local_follow_mode.py` (T-LOC-56, T-LOC-57), `tests/test_runs_and_weak_ends.py` (T-MCP-57).

### Proposed edges and review (D264)

- Records: `Transition.confidence` (high, medium, low; A184), `evidence` and `review` ("open", "accepted"; None for an edge never proposed), migration 0039; `transitions.create(..., proposal)` writes them with the edge, and `transitions.snapshot` keeps them in the history when `review` is set. `TransitionOut` carries them (`api/pathway.py`).
- `services/proposals.py`: `propose` (refused unless `in_playground`; an edge already there in the same direction is updated and opened again; two TSs refused; species through `species.attach`; steps by name through `steps.create` and `nodes.update`/`groups.update`; groups by label through `groups.reconnect`/`add_members`; never a branch), `accept`, `accept_all_high`, `reject` (deletes; the delete entry keeps the evidence), `fix` (moves one end, appends "Fixed by the user: …" to the evidence, stays open), `open_proposals`, `counts`, `warning`. All per-record history, so Claude's writes are its own (`history.SOURCE`, the autonomy ledger).
- Routes `api/proposals.py`: `POST /api/mechanism/propose` (MCP write tool `propose_mechanism`; its answer's `next` says to call `tidy_canvas`, since Tidy is the page's own code, D226), `GET /api/proposals` (read tool `list_proposals`), and the person's review, the app's page only (`playgrounds._from_the_page`) and in `test_mcp.py`'s NOT_OFFERED: `POST /api/transitions/{id}/accept`, `/reject`, `/fix` and `POST /api/transitions/accept-high`.
- Merge review: `playground_merge.proposal_warnings` (open rows of the playground's `transitions`) gives `MergeReviewOut.warnings` and `MergeResultOut.warnings`, never a blocker; `MergePlaygroundDialog` lists them ("Before merging").
- Own merges (D264c): `api/live.py` `_own_merge`, the `own` rule of `merge_nodes`: in a playground, both nodes and all that is theirs (`_own_nodes`) Claude's own; elsewhere it always asks. A194: two runs (`node_merge.runs`, levels both optimized at; the preview's `runs`) are refused there unless `anyway`.
- Frontend: `api.ts` `Confidence`, `acceptProposal`, `acceptHighProposals`, `rejectProposal`, `fixProposal`; `Canvas.tsx` `TransitionData.proposal`, the badge button (`ProposalClick` selects the edge) and the "To review" filter (`Filters.review`, not saved with the view; `canvasView.ts` `hiddenCount`, `openProposals`); `FilterMenu.tsx`'s Review box, the "To review (N)" toggle in `components/CanvasBar.tsx` and the palette command in `paletteEntries.ts`; `PathwayInspectors.tsx` `ProposalSection` (evidence, Accept, Fix…, Reject, Accept all high). Tokens `--proposal-{high,medium,low}-{text,bg,border}`.
- Tests: `tests/test_proposals.py` (T-PANEL-11 to T-PANEL-15), `e2e/playgrounds.spec.ts` (T-UI-118).

### Playbook and start action (D263 a, f, g, h)

- The playbook is a Claude Code project command: `src/chembook3d/assets/commands/build-mechanism.md` (frontmatter `description`, `argument-hint`; `$ARGUMENTS` is the folder, `--no-literature` and `--no-gaps`), copied by `claude_panel.write_commands` (`COMMANDS`, `COMMANDS_DIR`) into the panel's working folder at `.claude/commands/` on every start, so `/build-mechanism` loads it only for this task. It names the tools of PR 1–3 and `find_ts_partners` (`survey_folder`, `import_folder`, `group_structures`, `merge_nodes`, `compare_structures`, `find_ts_partners`, `find_direct_links`, `set_node_kind`, `start_local_follow_mode`, `get_follow_mode_ends`, `make_node_from_end`, `propose_mechanism`, `find_gaps`, `tidy_canvas`, `create_note`, `update_note`). `NOTEBOOK_GUIDE` has a three-line pointer to it.
- The start action (FR-PANEL-09): `components/BuildMechanism.tsx` `BuildMechanismDialog` (the folder through `FolderPicker` in its `folder` mode, the job limit `BUILD_JOB_LIMIT` of 4 h from `autonomy.JOB_LIMITS`, or `GAPS_JOB_LIMIT` 6 h while gaps are filled, the literature and gaps tick boxes; Start… shows `ClaudePanel.tsx`'s `AutonomyDialog` with `build`, which offers only "Make a playground and start" in an investigation and "Turn on and start" in a playground, and is skipped when the switch is on there already). `util.ts` `buildMechanismCommand` builds the line (the folder quoted when it has spaces, control characters taken out, `--no-literature`, `--no-gaps`).
- `App.tsx`: `building` (the dialog), opened from the Claude panel's menu (`ClaudePanel` `onBuildMechanism`, "More for Claude"), the palette and the start page's card (`StartPage.tsx` `onBuild`: New investigation first, `buildAfterCreate`); `startBuild` makes the playground through `makePlayground(..., alone, then)` (the backend turns Work on its own on there, `api/playgrounds.py`) and sets `buildRun` for the playground's folder. `ClaudePanel`'s `build` prop then turns the switch on at the build's limit if it is not already (`PUT /api/claude/autonomy`), starts a new conversation and types the line once the terminal has been quiet for `TYPE_AFTER_QUIET`, Enter `ENTER_AFTER` later, over the terminal WebSocket.
- Tests: `tests/test_build_mechanism.py` (T-PANEL-16, T-PANEL-17), `frontend/tests/util.test.mjs`, `e2e/build-mechanism.spec.ts` (T-UI-119, T-UI-120).

### Filling gaps (D265)

- `services/gaps.py` `find` (route `GET /api/mechanism/gaps` in `api/proposals.py`, MCP read tool `find_gaps`): the mechanism as units (`_mechanism`: a node, or a group standing for its representative or first member; edges by unit; `_Mechanism.own`: without a paper's, `paper_nodes.of_papers`, D347), then the holes of D265a as `Hole` (kind, `hole_id` from the kind and record ids, nodes, `what`, `fill`, bonds or difference), ordered by `KINDS` and a weight, at most `MAX_LISTED`: `_ts_end_holes` (a TS missing a side: a finished mode-follow's ends through `follow_mode.ends`, else its IRC's ends (`_read_irc`: the end's optimized structure, else the path's last point) through `_matching_units` (every member of a group, charge and multiplicity too, A249; an end the files optimized is filled as a node of its own, `IRC_NODE_FILL`, A240; `_other_direction_hole` for the side an IRC of one direction leaves open), else the pairs its mode moves, `structure_compare._active`; a "TS guess" or MACE guess TS just needs its edges; a side matched only reflected is `missing_mirror_image`, D267), `_pair_holes` over `_edge_pairs` (min–min edges no TS also joins and no other edges lead across, `_Mechanism.leads_to`, D335) and `_step_pairs` (`_chains`: steps by position per mechanism, `_canvas_sets`, D347, and branch; two steps next to each other whose units no edge path joins), compared with `structure_compare.compare` (summed with the edge's species, placed by `direct_links.placed`; a species or ligand arm that only binds a metal is no hole, `open_steps.is_coordination`), one to three bonds `missing_ts`, more or other atoms `missing_intermediate`, at most `MAX_PAIRS`; `_open_step_holes` (D334: `services/open_steps.py` `find`, the minima nothing joins that are one step apart: `_candidates`, `_steps`, `_composite`, `_mutual`, and an unlinked TS that links them, `_link_transition_states`); a group (A237) through `_Unit.with_member`: `_best_known_member` for open TSs, `_nearest_members` for joined pairs; `_unbalanced_holes` (source + joining species against target + leaving, as W-BALANCE); `_cycle_holes` (first and last minimum of a chain whose first holds a metal, `_same_molecule`). A195: the order is `Hole.order` (the tier `EDGE_ONLY`, `CERTAIN`, `ONE_STEP`, `EVIDENCE_FIRST`, `CHOICE`, then the weight, then the kind), across kinds; `_listed` keeps each kind's first `MIN_PER_KIND` places; `Hole.weak` holes (a mode-follow end with `returned_to_ts`, two ends on one structure, `_same_ends_hole`, a TS with no imaginary mode) go to the answer's `weak` (at most `MAX_WEAK`) and out of `count`; `_follow_end_hole` (a follow end that matches nothing and left the TS; `Hole.linked` when its TS is joined on the other side), `_end_weight` (two per hole closed and per step completed), `_follow_rows` and `_shared_ends` (ends of different TSs that `end_match` each other: one node fills them all, weighted by the whole cluster); the route's `kind` (one kind, or `weak`) and `offset`.
- Marking and the bound: `propose_mechanism`'s edge `hole` (`gaps.check_hole_id`; low only; evidence through `filled_evidence`, "Filled by Claude (hole …)"; an edge "filled by Claude" without one is refused) and `filled` [{hole, node_ids, what}] (`proposals._mark` → `gaps.mark_filled`: planned, " (MACE guess)" label suffix and tag `MACE_GUESS`, the hole in the notes; refused by `_higher_than_mace` when a calculation's level or geometry level ranks above `levels.MACHINE_LEARNED`). `gaps.check_bound` counts `filled_holes` (hole ids in filled edges' evidence and MACE guess nodes' notes, created since `api/proposals._since`: Work on its own's `since` when on, else the whole playground) and refuses past `MAX_FILLED` (D265d). No migration.
- The playbook's "Filling gaps (D265)" section (skipped with `--no-gaps`); the start dialog's "Fill gaps with MACE guesses" (`BuildMechanism.tsx` `gaps`, `GAPS_JOB_LIMIT` 6 h while ticked unless a limit was chosen, A185) and `util.ts` `buildMechanismCommand(folder, literature, gaps)`.
- Tests: `tests/test_gap_filling.py` (T-MCP-50, T-MCP-58, T-MCP-66, T-MCP-67, T-PANEL-18), `e2e/build-mechanism.spec.ts` (T-UI-120).

## Building a mechanism from a paper (D343, D346, A243)

### Coordinates printed in a paper

- `services/paper_lines.py` `coordinate`: whether a line of text gives an atom (the line forms of A243: symbol with or without a number, atomic number, Gaussian's orientation rows, PDB ATOM/HETATM, commas); `looks_like_atom` and `ends_with_atom` for a damaged one; the characters read as a minus sign (`PLAIN_MINUS`, `RARE_MINUS`, also used by `reported_energies.py`).
- `services/paper_structures.py`: `read` (a PDF through `pdfs.page_texts`, other files through `inspection.read_text_of`; the last `CACHED_FILES` kept by path, size and time), `find_sets` (`_run` follows a set, by the declared atom count where there is one, else `_uncounted`; `_label_of`, `_charge_and_multiplicity`, `_doubts`, `_doubt_as_one` for two sets that may be one, `_titles_below`), `listing` (the answer without coordinates, paged).
- `services/paper_pages.py` `without_furniture`: page numbers, running titles and footers left out. `services/paper_doubts.py`: the doubts themselves (distances, bohr, atom numbers, PDB names, lost lines, page breaks, `one_structure`) and their limits.
- `services/paper_nodes.py` `of_papers` (D347: the nodes that are a paper's, not the user's, for `gaps`, `follow_mode`, `ts_partners`, `direct_links` and `irc.make_node`; `left_out_note` says so) and `create`: all or none of the sets asked for (`_checked`: doubts without `anyway`, electron count), as planned nodes tagged "from a paper" with the source in the notes, in a grid right of the canvas (`imports.free_spot`).
- Routes `GET /api/papers/structures` and `POST /api/papers/structures/nodes` in `api/papers.py` (local page or Claude only); MCP tools `find_paper_structures` and `create_paper_nodes`.
- Tests: `tests/test_paper_structures.py` (T-MCP-69, T-MCP-70).

### Reported energies

- Record: `Node.reported`, a JSON list, migration 0042. One entry per value: `id`, `set_id`, the set's header (`citation`, `doi`, `quantity`, `energy_type`, `level`, `conditions`, `zero`), `file` (name only), `is_zero`, `name`, `printed`, `unit`, `value` (kcal/mol), `page`, `place`, `check` (text, not_in_text, unchecked when no file or page was named, picture, not_read, user), `note`. A list on the node, so history, node merge (`node_merge._reported_merged`: one entry per set, B's stays, a differing one of A's is named) and the read-only copy (`NodeOut.reported`) treat it as a field; a playground merge takes it value by value (`reported_merge`, A250). Not in `nodes.EDITABLE_FIELDS`, not copied by `nodes.derive`, not read by any energy (`energy_memo.UNUSED_NODE_COLUMNS`); Undo import keeps a node that holds some.
- `services/reported_energies.py`: `record` (all or nothing; `set_id` replaces the set on every node), `parse_printed`, the page check `_Pages`/`_holds_number` through `services/pdfs.py`, `sets`, `zero_node` and `rows` for the comparison (own values as `api/energies.relative_values` gives them; no value across other atoms for an unjoined node; never a difference), `update_entry`, `remove_entry`, `remove_set`.
- `api/reported_energies.py`: `POST /api/reported-energies`, `GET /api/reported-energies` and `GET /api/reported-energies/{set_id}/compare` (MCP `record_reported_energies`, `list_reported_energies`, `compare_reported_energies`); `PATCH`/`DELETE /api/reported-energies/nodes/{node_id}/{entry_id}` and `DELETE /api/reported-energies/{set_id}` are the app's page only.
- Tests: `tests/test_reported_energies.py` (T-EN-67, T-EN-68, T-OPS-27).

### Interface

- Start action (FR-PANEL-17): `components/BuildMechanism.tsx` `BuildDialog` (`BuildKind` 'folder' or 'paper'; both share `StartFrame`), `util.ts` `buildPaperCommand`, files picked with `ImportDialog.tsx` `FileBrowser`; offered in the Claude panel's menu (`ClaudePanel.tsx`), the palette and the start page. The playbook is `assets/commands/build-from-paper.md` (T-PANEL-26).
- `reported.ts`: the words for a check, the card's line and a history line. Card: `Canvas.tsx` `CardPaperLine` (`PAPER_LINE` adds to the estimated card and group cell heights), token `--paper-text`.
- `components/ReportedEnergies.tsx`: `ReportedSection` (node panel; read-only copy without its buttons) and `ReportedComparisonView` (Analyses, listed by `Analyses.tsx` `ReportedList`); CSV from `POST /api/reported-energies/{set_id}/table.csv`.
- Tests: `e2e/paper.spec.ts` (T-UI-134).

## Undoing an import (D102, A49)

- `services/import_undo.py` reads back from the history what one imported file wrote. `imports.commit` (`_StepsWriter`) writes it in a fixed order: the node created or the target's changed fields, a derived node, then each calculation with its incomplete tag, an ensemble's group last.
- `_import_entries` walks out from the calculations' entries by these rules, plus a later D100 repair onto the import's optimization.
- It plans the undo (what is removed, put back, kept, what blocks it, and in `affected` what else names a node it deletes, D321) and applies it as new history. A batch is undone last file first (its entry names each file's `source_file_id`).
- Routes `GET`/`POST /api/history/{entry_id}/undo` in `api/import_undo.py`. The preview runs in a rolled-back session; the stored copies are removed after the commit.
- `HistoryOut.undo` says which entries can be undone; `components/UndoImportDialog.tsx`; the MCP confirm action `undo_import` (one file only).

## Removing one calculation (D259)

- `services/calculation_removal.py`: `plan` follows `geometry_source_id` (D255) from the calculation to everything sitting on it and finds the files nothing else comes from; `apply` deletes them, writes one `remove_calculations` entry on the node and returns the copies to remove after the commit.
- Routes in `api/calculation_removal.py`: `GET /api/calculations/{id}/removal` (preview) and `DELETE /api/calculations/{id}`; the MCP confirm action `remove_calculation` (`api/live.py`).
- D286: `calculation_removal._find_earlier` reads the removed calculations' imports with `import_undo.records_of`; when one replaced the node's coordinates and no calculation that stays is at them, `Removal.earlier` (`earlier_coordinates` in the preview) goes back in `apply` unless `keep_coordinates` (`RemovalIn`, the confirm action's body, the dialog's check box in `RemoveCalculation`).
- `CalculationList.tsx` `RemoveCalculation` (Remove… in the record; beside it D308's `UseAsNodeGeometry`), `HistoryList.tsx` `describeRemoval`.
- D260 Replace: `imports._replace` (only for the node's own molecule, `_same_molecule`, D326; the plan's `replace`, `ImportOptions.replace`), applied first in `imports.commit` with `calculation_removal.plan_many`; `CommitResult.removed_copies` go after the commit (`routes.remove_after_commit`, `local_jobs._remove_after_commit`). A local job's `replace` makes `_import_result` store `replace_offer` and wait (`awaiting_choice`); `POST /api/local/jobs/{id}/replace` and the confirm action `replace_with_local_result`; `ImportDialog`'s Same level choice, `RefineDialog`'s offer box, `LocalJobsDialog`'s `ReplaceConfirm`.

## The node's geometry calculation (D308)

- `levels.node_geometry_calculation` finds the calculation the node's geometry is shown from (free optimization, then any optimization, then any calculation, the latest at the node's geometry within the tolerance); `levels.can_give_node_geometry` says another one has the node's atoms and a different structure.
- `CalculationOut.node_geometry` and `can_be_node_geometry` (`_calculation_out` in `api/routes.py`, so Claude's `list_calculations` and the read-only copy carry them); `POST /api/nodes/{node_id}/geometry-from/{calculation_id}` (`nodes.use_calculation_geometry`: one history entry of the node's coordinates, no derived node, 422 for another node's calculation, no structure or other atoms); the write tool `use_calculation_geometry` (`mcp_tools.py`).
- `CalculationList.tsx`: the "Node geometry" badge on the row and `UseAsNodeGeometry` in an expanded calculation (`api.useCalculationGeometry`). Nothing is stored: the choice is the node's coordinates, so later imports judge from them (D100, D246, D305).
- Tests: `tests/test_node_geometries.py` (T-ID-20), `frontend/e2e/node-panel.spec.ts` (T-UI-124; its files come from `tests/gaussian_text.py --geometry`, written by `global-setup.ts`).

## Merging two nodes (D262, A181, A182, A183)

- `services/node_merge.py`: `plan(session, source_id, into_id, Options, folder)` changes nothing and gives a `Merge`: refusals (`_refusals`, `_waiting_jobs` for local and cloud jobs not yet imported; an inverted centre from `atom_matching.match`), warnings (`real_changes`: A181's 1.2 × / 1.5 × rule, kept in `atom_matching` with `split_changes`; Match atoms' doubts; same-level geometries beyond the duplicate tolerance in `_plan_geometry`), the per-calculation atom maps (`_plan_calculations`, also pinning D255 links with `levels.rule_source`), the levels both nodes have and which counts (`_plan_energies`, set-aside keys), the geometry the kept node shows (`_plan_geometry`), its fields (`_plan_fields`), edges (`_plan_edges`) and the records naming the merged node (`_plan_records`), each as a description plus a write in `ops`. `apply` writes it with Core updates, deletes the merged node and keeps every changed row before and after (`_watched`, `_read`) in one `merge_nodes` history entry on the kept node (`old_value.rows`, and `modes`: the maps normal modes were reordered by).
- `services/atom_maps.py`: reordering per-atom data (`reordered`, `modes`, `mode_check`, `constraint_text`, `compose`), and `mapped_step`, through which `trajectory.read_steps` and `irc._read_step` read a merged calculation's file. Columns (migration 0038): `Calculation.atom_map`, `merged_from`, `set_aside`.
- Set aside (D262d): `energies.set_aside_at`, `energies.counted` in `NodeEnergies.energy`, `counterpoise`, `frequency_jobs`, `optimization_at`; `thermo_source` takes the frequency job only from the energy's own node; `levels.geometry_at_level` prefers geometries not set aside.
- Routes in `api/node_merge.py`: `POST /api/nodes/{id}/merge-preview` (MCP read tool `preview_node_merge`) and `POST /api/nodes/{id}/merge/{into_id}` (409 with the reasons when refused or warned without `anyway`); the MCP confirm action `merge_nodes` (`api/live.py` `_describe_merge`; it always asks, except two of Claude's own nodes in a playground while it works on its own, `_own_merge`, D264c). `CalculationOut.merged_from`, `renumbered`, `set_aside`.
- Frontend: `components/MergeNodesDialog.tsx` (the window: direction and Swap, refusals, the `AtomMatchReview` when numbered otherwise, warnings with Merge anyway, RMSDs, the shared levels table, the branch choice, what changes; a free species picks the other from `candidates`), opened by the selection's Merge… (`panelActions.ts` `merge`, `PathwayInspectors.tsx` `onMerge`) and a free species' "Merge another species into this one…" (`NodeInspector.tsx`, `appMenus.tsx` `nodeItems`); App's `nodeMerge` state. `api.ts` `previewNodeMerge`, `mergeNodes`, `MergePreview`; `CalculationList.tsx` badges "from “A”" and "set aside".
- Undo merge (D262h, A183): `services/node_merge_undo.py` works from the merge's entry alone: `plan` compares each row now with its `after` (`_later`: only the columns, or object keys, the merge changed; `view_state` never blocks) and looks for later calculations at a moved one's geometry; `apply` deletes rows the merge added, writes back rows it removed and puts back changed columns (`_put_back`) with foreign keys checked at the commit, leaving out what a deletion since would have taken (`_settle`, `_gone`; `_emptied` reads merges recorded before D321), reorders normal modes back through `atom_maps.inverse`, and records `undo_merge_nodes`. `undo_kinds` gives `node_merge` to `routes._history_list`; `standing_merge` is the guard at the top of `import_undo.plan` (`_merged`). Routes `GET`/`POST /api/node-merges/{entry_id}/undo` in `api/node_merge.py` (NOT_OFFERED). Frontend: `UndoNodeMergeDialog` in `MergeNodesDialog.tsx`, opened from `HistoryList` (Undo merge) in App's history page and `NodeInspector.tsx`; `describeNodeMerge`; `api.ts` `nodeMergeUndoPreview`, `undoNodeMerge`.
- Tests: `tests/test_node_merge.py` (T-ID-12 to T-ID-18, T-ID-21, T-ID-22), `e2e/atom-match.spec.ts` (T-UI-116, T-UI-117).

## Download file names

- Download file names built from the user's text (node, basis set, investigation) all go through `api/downloads.py` (`file_name`, `attachment`) and its mirror `fileName` in `frontend/src/util.ts`.
- Only <>:"/\|?* and control characters become `_`, so primes, spaces and Greek letters stay.
- The header carries an ASCII `filename` and the real name in `filename*`.
- `tests/fixtures/file-names.json` holds shared examples (text and the expected name), read by both `tests/test_downloads.py` and `frontend/tests/util.test.mjs`, so the two copies of the rule cannot drift apart. Add a case there, not to one side only.

## Atom matching (D113, A59, D243, A176)

- `services/atom_matching.py` matches the end's atoms to the start's numbering: bond graphs by the 3D view's rule, unique-surroundings anchors, growth bond by bond, Hungarian pairing by position for the rest, several starting orientations, handedness of centres (`repair`), like atoms that took each other's place (`untangle`, A246); scipy.
- `POST /api/atom-match` in `api/pathway.py` (MCP read tool `match_atoms`), nothing stored.
- A181's rule lives here too: `changes` (bonds formed and broken under a map), `split_changes` (real ones, within 1.2 × in one geometry and beyond 1.5 × (`OUTER_SCALE`) in the other, and weak ones) and `real_changes`, used by merging, the duplicate check and the folder tools.
- Saving (D243, A176): `POST /api/atom-match/save` (MCP write tool `renumber_atoms`) is `atom_matching.save_renumbered`: the end's own rows in the match's order, through `nodes.edit_in_place` (no calculations) or `nodes.derive` with the label “end (numbered as start)”. `nodes.edit_in_place` (also every in-place `set_geometry`, so Restore old value too) uses `nodes.reordering` to spot the same atoms in another order and `_renumber_atom_lists` to move the node's `AlignmentSetAtoms` and `StericProfileAtoms` numbers, keeping a current steric result current (`sterics.inputs`).
- `components/AtomMatchDialog.tsx` is the side-by-side review (`AtomMatchReview`, hand-fixed pairs, `titles` for the views' headings) and the window (`AtomMatchDialog`: the direction radios, Save with "Save anyway" for doubts, the download), opened by the selection inspector's "Match atoms…" (`onRenumbered` in App selects the saved node). `Viewer3D`'s `marks` draws its numbers and dashed bond changes.

## Pathway structure (D53, D66, D76, D88, D89, D192)

Routes for all of these are in `api/pathway.py`.

- `services/steps.py`: reaction steps; `step_of` is the step a node is in, its own or else its group's (D348, `stepOf` in `util.ts`).
- `services/branches.py`: branches, lineage, split.
- `services/transitions.py`: edges.
  - "Direct" means neither end is a TS, a group counting as one when its representative is (D53, D111).
  - Each end is drawn on a side of its box (D76), which the canvas connects in React Flow's loose mode.
  - D192: a new transition given no status starts done when both its ends are done, else planned (`default_status`); after that its status is the user's alone.
- `services/groups.py`: reconnect, add members, take one out and keep it (D88), dissolve, delete with contents. Members keep their branch (D66). A group also stores its member layout, and its members' order in `Node.group_position`, which every layout follows (D89).
- `services/layout.py`: arrange a branch by step.
- `services/group_populations.py`: a group's members' Boltzmann population % (D197): `GroupNode.show_populations`, migration 0030, the energy view's `populations`, `frontend/src/populations.ts` for the cards and the group's panel.

## Sub-investigations (D193, A128)

### Records and rules

- `services/sub_investigations.py` holds the rules for `SubInvestigation` (migration 0029: label, notes, `parent_id` for nesting, `pos_x`/`pos_y` on its parent's canvas, `face_id` a node inside shown as a picture) and `Node.canvas_id`/`GroupNode.canvas_id` (None: the main canvas).
- A group's members always share its canvas, so `groups._join` moves a joining node there (Q60).
- The box is never an edge end and has no energy (Q59). Transitions are unchanged; one crossing canvases is drawn to the box.
- `create`: the selection must be on one canvas; `with_groups` lets a member stand for its group. `move`: onto a non-empty canvas right of its content (`GAP`). `dissolve`: centred on the box. `delete`: with contents, innermost first. `_check_faces` clears a face that left. `summaries` counts what each holds at any depth.

### Routes and MCP tools

- Routes `/api/sub-investigations` in `api/sub_investigations.py`. `GET /api/canvas` carries `sub_investigations` and each node's and group's `canvas_id`.
- New nodes take `canvas_id` (`NodeIn`, `ImportOptions`, `BatchOptions`); a derived node, an IRC end and a scan path's node take their own node's.
- `view_state` keeps `canvas` (the open one) and boxes in `expanded`.
- MCP tools `create_sub_investigation`, `move_to_sub_investigation`, `update_sub_investigation`, `list_sub_investigations`; confirm actions `delete_sub_investigation`, `dissolve_sub_investigation`.

### Frontend

- `subCanvas.ts` holds which canvas a record is on and how the open one shows it (`visibleCanvases`, `placeOf`: on its own card, by the outermost closed box on a drawn canvas, or outside).
- `Canvas.tsx` takes `canvasId` (the open canvas) and draws:
  - a box as `csub` (`SubBox`: + is Expand here, the arrow or a double-click is Open);
  - an expanded box's inside as React Flow children placed from its content's corner (`origins`);
  - an end outside the open canvas as a faded `stub` at the rim, level with the box it joins and its arrows on the facing sides (`StubNode`, D211, D212; a click opens its canvas through `onOpenRecord`).
- `App.tsx` keeps `canvasId`: `openCanvas` while the box exists, `reveal` opens a selected record's canvas, Esc goes up, the breadcrumb `.crumbs` in the canvas bar (`components/CanvasBar.tsx`).
- `components/SubInvestigations.tsx` holds `SubInspector`, `NewSubDialog`, `MoveToDialog`, `BoxEndDialog` (an arrow drawn to a box ends at a node inside) and the Dissolve or Delete dialog.
- Elsewhere (FR-SUB-05): `subCanvas.placeText` ("in <box>", a transition by `transitionCanvas`, the innermost canvas holding both ends) and `placed` name where a record is in the overview's open items, the outline's node search, Ctrl K's node entries (group "Sub-investigations" opens boxes), the drawer's "Continue with" and the Analyses pickers. `openInside` is the card's open count. The outline's `SubInvestigations` section opens canvases.
- The read-only copy carries `canvas` in its view (`snapshot._view`, `ReaderView.canvas`) with the same breadcrumb, stubs and a box panel.

## Free species (D69, D72)

- A `Node` with `kind == "species"` is a substrate or fragment kept off the canvas. `TransitionSpecies` lists those that join or leave on a transition.
- `services/species.py` holds the rules: attach, kind changes, the balance added along a pathway, W-BALANCE. `pathways.profiles` and the energy view use it.
- D254: `api/energies.relative_values` applies `species.mismatch` to a card joined to the reference too, so cards and profiles agree.
- D221, W-COMPARE: `species.mismatch` says how a pathway point's atoms or charge, with its balance, differ from the reference's. `pathways.prepare` keeps it per point (`Prepared.mismatches`); `pathways.profiles` then gives the point `mismatch` and no `relative`, and the note `_compare_note`; the table's Check column and a turnover's message repeat it. `ProfileChart` shows it as the "n/a" label's tooltip.
- `balances_from` gives each node's balance along the route from the reference (D72), for node cards (the energy view's `relative`) and for pathways that miss the reference.
- D246: one free species holds every level of its molecule (see "Geometries at several levels"), so a pathway at a local composite level balances with it.
- D249: `species.issues` gives the checks of the species a balance adds, each naming its species. `pathways.profiles` adds them to the point's `check`; `api/energies.py` `_species_check` gives `EdgeValueOut.check` and `RelativeOut.check` (said in the edge's and card's tooltips: `Canvas.tsx` `edgeEnergy`, `cardEnergy.ts`); `selectivity.py` and `equilibrium.py` note each once.

## Resume overview (D191)

- `services/overview.py`, route `GET /api/overview` in `api/pathway.py`, shown by `components/Overview.tsx` whenever nothing is selected (chosen in `components/InspectorPane.tsx`).
- D191: planned transitions fold into one closed line at the end of the open items (`plannedEdges`), so edges drawn between finished nodes do not bury what is still to compute.

## Remembered view (D105, A52)

- `InvestigationInfo.view_state` (migration 0018) holds the energy level, type and reference, edge energies, filters, expanded groups (and D193 boxes), `canvas` (the open sub-investigation, D193) and the energy drawer: open, tab, and since D190 the open energy profile's id (`profile_id`) instead of pathways. The shape is `ViewState` in `api.ts`.
- `services/view_state.py` cleans what is saved and drops deleted records when it is read.
- `GET`/`PUT /api/view-state` (quiet in `live.QUIET`, not an MCP tool).
- `App.tsx` restores it once per investigation shown (`shown`) and saves every change after that. The drawer's tab and profile id live in `App`'s `drawerView` (type `DrawerView` in `EnergyDrawer.tsx`, `ViewState['drawer']` without `open`), and the drawer starts from them (`saved`).
- Until the restore has answered (`viewRestored === shown`) and the canvas has arrived (`canvasIn`), together `workReady`, the canvas bar and the work area are not drawn, so nothing chosen before the saved view arrives is overwritten, and a saved profile is never checked against the empty canvas, which listed every pathway as one that lost a node (`e2e/view-state.spec.ts`, "what is opened before the saved view arrives is kept" and "a pathway is not shown as lost while the canvas is still on its way").
- Switching notebooks (`resetInvestigation`): see "Notebook identity and ownership".

## Frontend main pieces

### App

- `App.tsx` holds the state, the effects and the layout: `useAppPage` wires one `use…` hook or plain function per subject together (the order of the hooks with effects matters), and `App` draws the page from sections (`StartScreen`, `WorkArea`, `SideSection`, `Overlays`…); the menus are in `appMenus.tsx`, the palette's entries in `paletteEntries.ts`, the windows in `dialogs.ts` and `components/AppDialogs.tsx`, and the app bar, the canvas bar and the inspector's choice of panel in `components/AppBar.tsx`, `CanvasBar.tsx` and `InspectorPane.tsx`.
- `App.tsx` holds the selection and the energy view (level, type, reference).
  - `reload` after a change fetches the canvas, the energy options and the energy view side by side, `loadView` keeping only the latest answer.
  - The history is fetched only while History is shown (`e2e/refetch.spec.ts`), `HISTORY_PAGE` entries with **Show older** for more (`HistoryList`'s `older`; also a node's own History).
  - Moving or resizing a note patches `canvas.notes` in place.
- The app bar (D180), `components/AppBar.tsx`: the investigation's commands in the `Menu` of `components/MoreMenu.tsx` on its name, the view tabs, the sync chip `SyncDialogs.SyncChip`.
- The canvas toolbar under it, `components/CanvasBar.tsx`: Fit and Export are drawn into it by `Canvas.tsx` through a portal (its `tools` prop).
- `components/StartPage.tsx` (D182): the start page with the ways in, the recent investigations (D235: with their playgrounds under them and a ⋯ menu with New playground…), and the Scan editor and Shut down set apart. D229: rows whose folder has no investigation (`recent_missing` from `GET /api/settings`, `settings.missing_recent`) show "Not found"; each row's × calls `DELETE /api/settings/recent` (`settings.forget_recent`). `components/EmptyState.tsx` (D182): what an empty view says, with buttons to start.

### Menus and command palette (D184)

- `appMenus.tsx`: what the right-click menus list (`menuContent`; `nodeItems`, `groupItems`, `subItems`, `edgeItems`, `selectionItems`) and the investigation menu (`investigationItems`), read from a `MenuContext` that `App.tsx` builds each render.
- `paletteEntries.ts` (`paletteEntries`, `PaletteContext`): what the command palette lists, the selection's menu entries among them.
- `components/CommandPalette.tsx`: the command palette (Ctrl K) over nodes, sub-investigations, branches, steps and commands, and the keyboard shortcuts list ("?"). Its export commands ask the drawer (`export:csv|png|svg`, which waits for the numbers or says why there are none) and the canvas (`export:<full|viewport>:<png|svg>`).
- `components/ContextMenu.tsx`: right-click menus at the pointer, with the entries of the shared menu lists (D179, D180).
- `menuKeys.ts`: the keys of the menu lists, shared by the button menus and the right-click menus.
- `panelActions.ts` (`PanelAction`): a panel's button row, which its record's right-click menu offers too.
- D314 (d), "Add to energy profile ▸" in a node's and group's menu (and so the palette): `addToProfile` in `appMenus.tsx` builds it from `placing`, filled by an effect keyed on the target (`placeTarget`) and the open profile (`drawerView.profile_id`, else the first): `api.energyProfiles()` then `api.pathwayPlacements` (`POST /api/pathways/placements`; MCP `pathway_placements`; `pathways.placements` in `services/pathways.py`: after the last step when a transition joins the node, else when walking on one way along the arrows reaches it; before the first step the same backwards; a closed pathway or a node already on it fits nothing). Pathway names come from `pathwayLegend` in `profileStyle.ts`. A choice runs `placeOnProfile`: opens the drawer and asks it `place:<after|before>:<pathway>:<node>:<profile>`.

### Canvas

- `components/Canvas.tsx` is the React Flow canvas, memoised (`CanvasPane`). Enter, Space and Escape on a focused card or arrow also set the app's selection (`onElementKey`, D330; React Flow sets only its own).
  - The app hands it handlers kept stable by `stable.ts`'s `useStable`, and the selection is added in a pass after the cards are built, so a click or an unrelated render of the app redraws no other card or arrow. Its own copy of the nodes keeps measured sizes.
  - Edge labels are placed clear of each other and of the cards by `labelLayout.ts` (D98); a label whose line and neighbourhood have not changed keeps its placement, so dragging stays quick.
  - Positions saved on the page win over a canvas fetched before the save was in (`savedPositions.ts`).
  - An edge on the same side of two lined-up boxes bows out from it (`bowedOut`, D147).
  - `components/MoleculeSketch.tsx` (D43): the card's ball-and-stick picture in structure view mode, drawn as SVG.
- Tidy (D199) measures the boxes drawn at the top of the open canvas and hands them to `tidy.ts`, which lays them out in step columns, orders the columns against crossings and keeps them apart.
- Tidy with springs (D207), or in place (D208: ELK's interactive mode), hands them instead to `elkTidy.ts`: ELK's stress layout, arrow lengths from box sizes plus the `tidy_arrow_room` setting (D209), loaded through the `springLayout` prop so the read-only copy does not carry it. After `settle`, `uncross.ts` (D313) moves boxes to remove crossing arrows, and arrows through a card, when the stress it adds is under the crossing weight per crossing (swaps, nudges, turned parts, flipped parts; `CROSSING_WEIGHT`, A227). It turns the arrows' ends to face each other (`facingSides`, `TidySides`).
- `App.tsx` saves the positions and the sides and keeps the one-step Undo tidy.
- D210, expand or collapse all groups: `setGroupsOpen` in `App.tsx`. `groupsToOpen` is true when some group on the open canvas is collapsed. The controls are the canvas bar's Expand groups/Collapse groups button in `Canvas.tsx`, and the `groupsItems` entries "Expand all groups"/"Collapse all groups", offered in the command palette (`paletteEntries.ts`).
- D344: `buildContext.ts` (`BuildContext`, fed from `CanvasPane`'s `build` and `drawCanvas`'s `drawnAs`, which says which card stands for a record) and `components/BuildMarks.tsx`: `BuildMark` beside each card (the ring of a step, the halo of the node pointed at, "+ Next" and "+ Before") and `BuildLine` under an arrow. Only these read the context, so no card is drawn again. They are left out of the saved image.

### Outline and side panel

- `Outline.tsx`: the steps, branches and search beside the canvas (D178: heads that fold, kept in localStorage; a step's actions on hover or focus, Alt+↑/↓ and drag by the grip; one-line node rows from `NodeRow.tsx`, shared with the read-only copy).
- Outline width and long names (D300): `.outline-section` is one `minmax(0, 1fr)` column and `.outline` hides sideways overflow, so a long name is cut with an ellipsis (full name in `title`) and never widens the sidebar or hides a head's buttons. The drag handle (`.outline-resize`, a `role="separator"` beside the aside in `.outline-shell`) is in `Outline.tsx`; the 200–600 px / half-window clamp and the saved width (`chembook3d.outlineWidth`) are in `src/outlineWidth.ts` (`tests/outline-width.test.mjs`, `e2e/outline.spec.ts`). The read-only copy and the Analyses list get the CSS but no handle.
- `NodeInspector.tsx` and `PathwayInspectors.tsx`: the side panel. The node panel's sticky header (D179): stat strip with the card's ΔX from `cardEnergy.ts` (which `Canvas.tsx` uses too) and the imaginary count of the value's `check_calculation_id` (D250, `energies.Value`), the ⋯ `MoreMenu.tsx`, the jump bar over one scroll.
- In the node panel: `components/CalculationList.tsx` lists the node's calculations and results (`ResultValues`), `components/HistoryList.tsx` the history (also the History view), `components/Vibrations.tsx` picks a vibrational mode, imaginary first.

### Unsaved text, saves and windows (D323)

- `drafts.ts`: `useDraft` keeps a text not saved yet per investigation folder and record (memory and the tab's sessionStorage) and tells when the stored text changed meanwhile. Used by `Fields.tsx`'s `Notes` and `XyzEditor.tsx`; `NoteEditor.tsx` keeps its fields with `keepDraft` when it is closed from outside. These editors' React key is the record's id, never the stored text, which would remount them on a change made elsewhere.
- `drafts.ts` `useSent`: a stored value as it will be once what was sent has arrived. A list saved whole (tags, parent branches, equilibrium members) is built from its `current`, not from the loaded record. `useField` (behind `TextField` and `IntField`) is on it. A save answers `Saved`: false when it was refused.
- `components/Modal.tsx` keeps the stack of open windows: Escape and Tab go to the top one. It also moves the focus in and back (`firstStop`, D330a). `components/ConfirmDialog.tsx` is the one delete or remove question, with its busy state and its error (D330b). `above` puts a window over all others (Claude's question).
- A new window that acts on records must be closed in `App.tsx`'s `resetInvestigation`.

### 3D view and structures

- `Viewer3D.tsx`: the view-only 3Dmol viewer. `components/PopOut.tsx` and `popOut.ts` (D82): the pop-out 3D view, its place and size remembered per browser.
- `chem.ts`: xyz parsing, bonds, measurements, the card orientation (a quaternion matching 3Dmol's view rotation, D74) and which hydrogens to hide (D75).
- `display.ts` shares the hydrogens setting with every viewer and card.

### Energy drawer and saved profiles (D106, D189, D190, D194, D195, D205, D221, D228, D314)

- `EnergyDrawer.tsx`: the pathways, profile and energy table below the canvas (the table drawn by `components/EnergyTableView.tsx`, shared with the read-only copy).
- Its height is dragged from the top edge, its list hideable, the profile zoomed; kept in localStorage (D106).
- D189: each pathway's "Continue with" is asked for again with `pathways.extend(..., follow=False)` after Undo step, when a profile is opened and whenever the canvas changes. While the drawer is closed it asks for no profile, table or ways on, except the numbers for a figure Claude asked for.
- D190: the pathways belong to the saved energy profile the drawer has open: `services/energy_profiles.py` (`EnergyProfile`, migration 0028, not in the history), routes `api/energy_profiles.py` (quiet in `live.QUIET`), MCP tools `list_energy_profiles` and, D227, `create_`, `update_`, `duplicate_` and `delete_energy_profile`. Repair `energy_profiles` makes the old drawer pathways "Profile 1". Saved on every change. A pathway added while they load joins the one that opens, and an answer about a pathway of a profile no longer open is dropped. The Analyses view lists them.
- Each pathway has `shown` and:
  - D194 `shifts`: a step moved whole columns later along the axis with every step after it (`ProfileChart`'s `shifts` prop).
  - D195 `colour`: picked on the pathway's swatch (`components/PathwayColour.tsx`; its colour field and the branch's are `ColourInput.tsx`, which saves on the DOM's `change`). It wins over the branch's colour and the style's set (`profileStyle.pathwayColours(..., chosen)`, `ProfileChart`'s `chosen` prop).
- D205: the profile's own `reference_id` (migration 0031): the drawer's "Reference node", apart from the cards' reference in `App`. `onPathsChange` hands it to the read-only copy as `profile_reference_id`.
- D228, editing a pathway: `services/pathways.py` `extend` (an edge into a group leads to the group; `back` grows at the start; `before` beside `choices`, each with `against` for an arrow drawn the other way) and `alternatives` (what a step can be swapped for; route `POST /api/pathways/alternatives`, MCP `list_pathway_alternatives`). In `EnergyDrawer.tsx`: `ChoiceRow` (the "Start before" and "Continue with" rows on each pathway card, along-arrow ways only) and `extendBack`.
- D314, a step's actions, all in `EnergyDrawer.tsx`: `stepActions(tools, step)` is the one list of a step's actions (`MenuItem[]` with the heading); `stepMenuContent` hands it to the right-click `ContextMenu` (`openStep` below a name in the list, `openStepAt` at the pointer on a chart level) and `StepPanel` draws it as buttons, with the move row (`MOVE_ENTRY`, `RESET_ENTRY` left out of the buttons), so the two cannot drift apart. `picked` is the chosen step (pathway index, place, node); `findStep` finds it again each render, by place or else by node (A228), and the list is shown when it is gone; `choose` sets it (a click on a name, on a chart level through `Pointing.onChoose`, or the menu's Move along the axis); `Pointing.onMenu` in `ProfileChart.tsx` is the right-click. `loadWays` asks for what a step can swap for and the ways on and in that its pathway does not list (`POST /api/pathways/alternatives`, `/pathways/extend` with `follow` off, `back` for the ways in); `continueWith` and `startBefore` grow the pathway on its last or first step and otherwise add a new pathway through `addPath`. Never in a saved figure (`Pointing` is on screen only).
- D314 (d), in `EnergyDrawer.tsx`: the `place:` request (`placeAsked`, kept until the asked profile is the open one, which it opens if not) asks `/pathways/placements` again for the pathway as the drawer has it now, then `extend(…, false)` after the last step or `growBack` (what `extendBack` uses; the moves along the axis are re-counted) before the first, or shows the reason with `setError`.
- D221, the pathways list's safety net, all in `EnergyDrawer.tsx`: `remove`/`restore` and the `notice` line (Undo for the last pathway removed; "already in this profile" from `addPath`, which compares the ids with `pathsRef`). Pathways that lost a node come from the API as `lost` (`energy_profiles.split_paths`), ride at the end of `paths`, are drawn as `.lost-path` cards and saved back with the rest.

### Profile chart and style (D106–D111, D181)

- `ProfileChart.tsx` draws a profile in the app's profile style, set in `ProfileStyleDialog.tsx`. Its pure maths is in `profileAxis.ts`: the y range (`valueRange`), round ticks and their decimals, and text widths and wrapping (D198).
- D181: the drawer and the read-only copy pass `textScale={SCREEN_TEXT}` and `pointing`, for the hover tooltip, click to select and the selection's halo. PNG and SVG are saved from `profileFigure.figureOf`, a fresh render without either, so nothing on screen reaches them.
- D106: the setting `profile_style`, cleaned by `settings.clean_profile_style`; presets `PROFILE_PRESETS` mirrored as `SCREEN_STYLE` in `profileStyle.ts`, which also saves the PNG and SVG.
- D108: `edge_tags` hides the "no TS" tags, and a top-right legend moves below the title where the title, measured in the figure's font, would reach it.
- D109: `name_position: "bottom"` writes node names in a row under the plot.
- D110: labels of levels close together in one column stack above and below the cluster, never beside it.
- D111: a node several pathways share at the same energy is drawn in the text colour.

## Overlays (D80, A31)

- `services/geometry.place` fits on all atoms, on chosen atom pairs or not at all, optionally allowing a mirror image.
- `services/alignment.py` checks the atom lists (1-based, of the full structure) and keeps the named alignment sets (`AlignmentSet`, migration 0009; not in the history, A31).
- Routes `POST /api/overlay` and `/api/alignment-sets` are in `api/pathway.py`.
- `components/OverlayDialog.tsx` is the dialog. `Viewer3D` can hide a model, collect picked atoms and hand out a PNG.

## Notes pinned to node cards (D85, A35)

- `services/notes.py` keeps `NodeNote` (corner, colour, title, width, collapsed, and the text as a small HTML subset that `clean_body` rebuilds) and `NoteImage` (pictures named by their SHA-256; `clean_svg` strips scripts, handlers, embedded documents and outside links). Migration 0013.
- Changes are in the history under the node's id with record type "note".
- Routes are in `api/notes.py`. `GET /api/canvas` carries the notes, and the read-only copy carries the pictures as data URLs (`note_images`).
- Frontend: `notes.ts` mirrors the cleaning; `components/NoteContent.tsx` draws a note as React elements (never as inserted HTML) and holds the side-panel section; `components/NoteEditor.tsx` is the dialog with paste, drop and the ChemDraw advice.
- `components/CanvasNotes.tsx` draws them on the card: stacked in its corners or floating (D87, A37, migration 0014: `placement`, the offset from the corner, a line, `height`), dragged by the head and resized from the outer corner.

## Energies (EN-3, EN-4, EN-7)

### Values, levels and pathways

- `thermochem.py` computes quasi-harmonic G from stored frequency results. It mirrors the reference script; tests compare both. A linear molecule gets the linear rigid rotor (`_linear`, D164), checked against Gaussian on `HCN_singlet.out` and `gaussian_text.co2_freq`. A single atom has translation and electronic entropy only (`_single_atom`, D328); `thermo_model.is_single_atom` says so from the calculation's geometry, and `thermo_model.has_thermochemistry` is what makes a frequency job a thermo source.
- `services/energies.py` resolves E/H/G/G_qh at a composite level key `levelId~geometryLevelId`.
- D251: `energies.LEVEL_KEY_TABLES`/`LEVEL_KEY_MODELS` list the records that keep a level key (selectivities, turnovers, conformer equilibria) and `rekey_saved` moves them and the remembered view; repairs, `playground_merge` and its undo use them. `routes._follow_level` moves them after a level override that leaves the old level empty; `level_gone` gives each analysis its note.
- `services/pathways.py` builds pathways (also across edges drawn to or from a group: `_sides`, `_onward`, D108), profiles and the energy table (values pre-formatted, CSV uses the same strings, T-EN-08).
- Routes in `api/energies.py`.
- D344, building a pathway on the canvas. `PathOut.transitions` (`pathways._extended`) says which arrow each step follows. In `components/EnergyDrawer.tsx` one `Path` has `building` (never saved; `buildingOnly`, on for a pathway started from a node); `useWayEnergies` asks `/energies/profile` once more with every way on and in as `candidates`, each valued by itself as the profile will be after its click (A247, `pathways.profiles_with_candidates`), for the numbers and "‡" on the buttons; `useBuildReport` hands the app a `CanvasBuild`; the request `build:<after|before>:<node>` takes a way as its button does. `canvasBuild.ts` holds the types and the pure parts (`frontend/tests/canvas-build.test.mjs`). The marks are under Frontend main pieces, Canvas.
- D257: `services/energy_memo.py` keeps each node's answers between requests (`Memo`, one per open investigation, made by `investigation._keep_energies` and handed to every session as `session.info["energy_memo"]`). Temporary triggers on each connection call `chembook_touch` on writes (`NODE_TABLES`, `CALCULATION_TABLES`; `UNUSED_TABLES` and `UNUSED_NODE_COLUMNS` touch nothing; any other table touches every node); `_on_commit`/`_on_checkin` turn them into revisions, `_on_begin` notes the count a session began at, and `Memo.entry` gives a node's `Entry` or nothing when the session wrote or began before the change landed. `NodeEnergies._kept` wraps `value`, `available`, `thermo_of`, `job_temperature` and `has_counterpoise`; `by_key` is sorted (`_sort`) only when an answer is not kept, and `Energies._read_rest` reads the calculations of every node lacking it in one query.
- A node's energies come only from calculations for its own charge and multiplicity (D155, `NodeEnergies.other_state`); two states at one level give n/a, never the latest.
- A single point on a node's own DFT geometry (D305) is the composite level "single point // geometry level" in `get_energy_options`; `get_energy_view` at it gives the single point's E and its energy plus the geometry level's thermal correction for H, G and G_qh (T-EN-64, `tests/test_energy_qz_dz.py`). A route still split into X and "X-dft" shows each node at its own levels only; `merge_nodes` (D262) joins them.

### Thermochemistry settings (D159, D95, D183)

- The G_qh temperature and cutoff and the 1 M standard state (D95) belong to the investigation: `InvestigationInfo.qh_temperature`, `qh_cutoff`, `standard_state`, migration 0023.
- `services/thermo_settings.py`: `settings(session)` is the app's settings with them in place; `update` records each change in the history as record type "thermochemistry".
- The app's values are only the default for new investigations, taken once by an older one through the repair `thermochemistry`.
- `/api/settings` reads and writes the open investigation's; `thermo_scope` and `thermo_defaults` say which.
- D252: the geometry tolerance is kept the same way: `InvestigationInfo.geometry_tolerance` (migration 0036), `thermo_settings.tolerance(session)` (also in `settings(session)`), seeded by the repair `geometry_tolerance`, merged with the thermochemistry (`playground_merge.THERMO_FIELDS`). Every matcher reads it there, never `app_settings.load()`. Its Settings section is `tolerance` in `SettingsDialog.tsx`.
- `components/ThermoSettings.tsx`'s `thermoSection` is its section of `components/SettingsDialog.tsx`, the two-pane Settings dialog of D183: sections under This computer and This investigation, a scope badge on each, a search, one row per setting with `NumberSetting`'s unit inside the field. Every save there goes through `SettingsDialog`'s `attempt`, which says a failure beside the buttons (D330); `NumberSetting` shows the stored value.
- `NodeEnergies` adds `thermochem.standard_state_correction` to G and G_qh, and the results name it (`standard_state`) so the labels can.

### Checks and W-* warnings (D154, D158, D162, D245)

- Every `Value` carries `check` (D154): `NodeEnergies.check` judges the frequency job at the geometry level against the node's role (`frequency_issues`). Issues are listed in `check.issues`; profiles, the table's "Check" column, selectivities and turnovers pass it on.
- D158 W-FREQ-NONSTAT (`not_stationary`): the criteria Gaussian's table after a frequency job did not meet, kept in the result's `printed` under `parsers.common.NOT_STATIONARY`. Repair `frequency_stationary` for older imports.
- Also W-OPT-INC and W-TERM.
- D162 W-SPIN: the parsers keep ⟨S²⟩ in `printed` under `parsers.common.S2`, `S2_AFTER`, `S2_IDEAL`. `services/spin.py` judges it against S(S+1), also for the calculation's own warning and the import preview. `CalculationOut.spin` shows it. Repair `spin_values`.
- D245 W-ML-THERMO: `NodeEnergies.value` adds `machine_learned_thermo_issue` last to the check of an H, G or G_qh value (not n/a) whose `thermo_source` is at a level whose program is in `MACHINE_LEARNED_THERMO` (MACE). Not in the node's own warnings. Tests: `tests/test_ml_thermo.py`.
- `warnings.node_warnings` checks the latest frequency job at each composite level (`NodeEnergies.frequency_jobs`), naming the level.
- D299: `warnings.node_warnings` leaves out the own warnings of every optimization in `warnings.superseded` (all but `levels.node_geometry_optimization`, once the node's geometry came from a free one). `NodeEnergies._geometry_issues` adds W-CONSTRAINED and W-GEOM (`levels.off_node_geometries`, shared with the calculation's own W-GEOM) to a value's check. D342: `levels.frequency_of_held` keeps W-GEOM off a frequency job at a held optimization's end beside the node's geometry. `cardEnergy.ts` keeps the value's `issues`; `cardWarnings`/`levelWarnings` add its W-CONSTRAINED, W-GEOM, W-TERM and W-SPIN to the card's ⚠ and the panel's header. Tests: `tests/test_pre_optimization.py` (T-EN-63), `frontend/tests/card-warnings.test.mjs`.
- `Canvas.tsx`'s group head shows its members' warnings (`memberWarnings`).

### Counterpoise and ONIOM (D161)

- `gaussian._StepReader` takes a `Counterpoise=N` step's corrected total (skipping the fragments) and keeps the BSSE as `printed["bsse"]` (`common.BSSE`).
- An ONIOM step gives its extrapolated energy, with the route word as its method (`gaussian.is_oniom`; `levels.canonical_method` per layer).
- `energies.bsse_of` reads the BSSE back. A counterpoise job counts as the uncorrected complex unless `Energies(bsse=True)` (`bsse` on `/api/energies/view` and `ProfileIn`; "With BSSE" in `components/CanvasBar.tsx`, its state in `App.tsx`, not remembered).
- Repair `counterpoise_energies`.

### Temperature, standard state and concentration (D160)

- G is the file's, at its job temperature, so `NodeEnergies._standard_state` takes its 1 M shift there (G_qh's at the G_qh temperature).
- W-TEMP (`check`, `Energies.temperature_note`) marks H and G at another temperature. `job_temperatures` (per level in the options, per profile, in analyses) name G's in `energyTypeName`, which always names the standard state.
- `species.standard_state_note` is W-STDSTATE (species at 1 atm in a solvation model).
- Profiles, tables and the energy view carry both as `notes` (`components/EnergyNotes.tsx`).
- A free species' own concentration is `Node.concentration` (migration 0024, `services/concentrations.py` with the `SOLVENTS` table, `components/SpeciesConcentration.tsx` in its panel).

### G model and frequency scale (D163)

- The parsers keep `g_model` (Gaussian RRHO, ORCA qRRHO, xTB mRRHO) and `frequency_scale` in a frequency step's `printed` (`common.set_thermo_model`; repair `thermo_models`).
- `services/thermo_model.py` reads them back (`of`; ORCA's frequencies are already scaled).
- `Energies.mixing` adds W-SCALE and W-G-MODEL to the check across a composite level.
- `CalculationOut.thermo` and the table's "Thermochemistry" column show them; `components/GModelBadge.tsx` names the model beside G.

### Printed-G pressure guard (S01, D57/D95/D160)

- `energies.printed_g_pressure_issue` rejects an explicit source pressure other than 1 atm before standard-state or species-concentration handling. The value is unavailable with W-PRESSURE in its message and check; source pressure, printed correction and calculation IDs remain accessible.
- `warnings.calculation_warnings` also shows the reason on frequency calculations and their nodes, including when G is absent from the options.
- E/H and G_qh keep their existing behavior: G_qh recomputes translation at 1 atm independently and receives no extra source-pressure shift. Missing source pressure keeps the existing input convention.
- `tests/test_pressure.py` checks 0.1/1/10 atm through the parser and direct SQLite services, standard states, species concentrations, composite sources, profiles/table checks, warnings and unchanged 1-atm balances and stored data.

## Selectivity (D83, A34)

- `services/selectivity.py` keeps the saved selectivities: `Selectivity` with `SelectivityOutcome` and `SelectivityMember` (a TS node or a group whose members all count); migration 0011; in the history.
- The result: one composite level and energy type with no fallback, the same atoms and charge, ΔΔG‡ and percentages both as a Boltzmann sum over each outcome's TSs and from its lowest TS, ee or de, the experiment.
- With a `reference_id` (D103, migration 0017) each TS is balanced by `species.balances_from` the reference, as node cards are, and the atom check includes the species.
- G_qh is recomputed at the selectivity's temperature (`Energies(temperature=…)`).
- Rejected, failed and superseded members are left out, and a duplicate member (geometry and energy) counts once (D156: `LEFT_OUT`, `drop_duplicates`, the one check also used by `equilibrium`, for its members and its next step (D328), and by `group_populations`). D254: the geometries compared are those at the analysis's geometry level (`levels.geometry_at_level`).
- Routes are in `api/selectivity.py`. `components/Analyses.tsx` is the Analyses view (a tab beside History); the selection inspector's "Selectivity…" makes one outcome per selected TS or group.

## Turnover (D86, A36)

- `services/turnover.py` keeps the saved turnovers (`Turnover`, migration 0012; the pathway as a JSON list of node and group ids, a comparison with another turnover; in the history).
- It computes the energetic-span model: the cycle from the node a closed pathway returns to, valued with `pathways.profiles` from its first node (so free species give ΔG_r), the full TOF formula, degrees of TOF control, and the TDTS and TDI as the pair with the largest span δE (D328; `span_model`, tested against the exact steady-state rate).
- Routes are in `api/turnover.py`. The Analyses view lists turnovers below selectivities, and a closed pathway in the energy drawer has "Turnover". `ProfileChart` takes `marks` for the TDTS and TDI.

## Conformer equilibrium (D171, D173)

- `services/equilibrium.py` keeps the saved conformer equilibria (`ConformerEquilibrium`, migration 0026 `0026_conformer_equilibria.py`; in the history as record type "equilibrium") and computes the result.
  - Members are nodes and groups; a TS node is a barrier, every other node a conformer. `rate_matrix` (`eyring` rates) gives relaxation times, the time to equilibrium from `start_id` and populations against time.
  - D173, Curtin–Hammett: `next_ids` (migration 0027 `0027_next_step.py`) names the TSs of the step that follows, summed from the pool of the lowest conformer's set (`_next_step`).
- Routes `/api/equilibria` and `/api/equilibria/{equilibrium_id}/result` in `api/equilibrium.py`.
- MCP tools `list_conformer_equilibria`, `get_conformer_equilibrium_result`, `create_conformer_equilibrium`, `update_conformer_equilibrium`; confirm action `delete_conformer_equilibrium`.
- `components/Equilibrium.tsx` (`EquilibriumEditor`), listed in the Analyses view.
- Tests: `tests/test_equilibrium.py`, `frontend/e2e/equilibrium.spec.ts`.

## Buried volume and steric maps (D81, A32)

- `services/sterics.py` keeps the named steric profiles: `StericProfile`, migration 0010; per node `StericProfileAtoms` with the centre, orientation and left-out atoms and the last result with the inputs it came from, so it can say why a result is out of date; not in the history.
- It orients the structure in SambVca's frame, passes it to morfeus for %V_bur, quadrants and octants (the centre goes in as one extra point at the origin, so a centroid works) and computes the steric map itself.
- Routes are in `api/sterics.py`.
- `components/Sterics.tsx` holds the inspector's Sterics section, the settings and atoms dialogs (picking, `chem.fragment`), the map canvas and the comparison dialog, opened from the branch, group and selection inspectors and from each pathway in the drawer.
- `tests/fixtures/sterics/` holds morfeus's SambVca reference set.

## Step movie (D101, A48)

- The parsers keep each structure's SCF energy, its scan point and which structures an optimization converged on (`ParsedStep.geometry_energies`, `geometry_points`, `converged_geometries`, `scan`).
- Nothing is stored: `services/trajectory.py` reads the copied file again (`GET /api/calculations/{id}/steps`, not an MCP tool), merges a structure printed twice and turns each onto the calculation's final geometry.
- `components/StepMovie.tsx` is the player under the 3D view (passed as `Viewer3D`'s `below`, so it goes into the pop-out). `Viewer3D`'s `trajectory` shows one structure of a 3Dmol multi-frame model.
- The player's controls are `components/FramePlayer.tsx` with `useFramePlayer` (`src/framePlayer.ts`), shared with Inspect, the Scan editor and the IRC window.

### Convergence criteria (D123b)

- `ParsedStep.geometry_criteria` holds per structure the `Criterion`s the optimizer printed for it: Gaussian's Berny table and predicted change on the last structure read; ORCA's "Geometry convergence" on its cycle's structure; xTB's output only its last cycle's energy change and gradient norm, on the final structure (`xtb.criteria` against `xtb.thresholds_of` or `OPT_LEVELS`).
- Carried by `trajectory.Frame.criteria` (a structure printed twice keeps the earlier table when the later has none) to the steps API.
- `StepMovie`'s `Convergence` is the table with a log-scale line per criterion.

### xTB scans (D112, A58)

- `xtb.parse_structures` reads an `xtbscan.log` or a scan path's `path.xyz` (comment lines `energy:`, optional `stage:` and a closing `call:` with the xtb command line) as one step of type other with route `xtb.SCAN_ROUTE`, scan "relaxed" and `ParsedStep.node_geometry` (`xtb.representative`: the highest top, else the middle point), which `final_geometry` returns.
- The level comes from `call:`, else from the xTB output beside it found by `imports.scan_outputs` (file browser only, `read_file`'s `folder`), else xTB's defaults with W-PARSE.
- "Use this structure" is `trajectory.use_frame` (`POST /api/calculations/{id}/steps/{frame}/use`, not an MCP tool): in place on a node whose calculations are all such scans (`changes_in_place`, also the scan's geometry and energy), else `nodes.derive`.

### Trimming a scan path (D117, A63)

- `Calculation.removed_points` (migration 0019) lists the scan points left out.
- `trajectory.trim_of` marks them on the frames and describes the kept path (`Trim`: top by `xtb.representative` over the kept points, the frame the calculation shows and whether that is the automatic top, cuts with `pathtools.rmsd` jumps, `pathtools._spikes`).
- `trajectory.trim` records one `removed_points` history entry and moves the node with `use_frame` when it showed the automatic top.
- `POST /api/calculations/{id}/steps/trim` and `/trim-preview` (quiet), not MCP tools.
- `StepMovie` hides removed points unless "Show removed", and its chart selects a section by dragging. `HistoryList.describeTrim` shows the points as runs.

## Inspect window (D123c, A70)

- `services/inspection.py` reads a file without importing it (`read`, `read_path`): `imports.read_file` plus `xtb.parse_optimization_log` for `xtbopt.log` (the xTB output beside it found by `imports.scan_outputs(folder, xtb.wrote_optimization_log)`) and its own reader for other xyz files. Each step's structures go through `trajectory.frames_of` (shared with the step movie). A parser failing on a cut-off end is retried without the last `CUT_BACK` lines.
- Routes `/api/inspections` in `api/inspect.py`: open (also a local job with `job`, D220, `_read_job`, the job's status in `job`, no import); `/refresh`; close; `/import` staging the copy as `/imports/from-path` or the remote import does. Page only, quiet in `live.QUIET`, not MCP tools.
- `Inspections` in `app.state` keeps each window's path and, for a server file, its temporary copy (`_copy_down`), closed on shutdown.
- Frontend `components/InspectWindow.tsx` uses `StepMovie`'s exported `EnergyChart` and `Convergence`; a scan's "Converged points only" as in the step movie (D125). Its player is `FramePlayer`. Opened from:
  - `LocalJobsDialog`'s Inspect (D220: `InspectTarget.job`, status line, every 5 s while the job runs, no Import);
  - `ImportDialog`'s file browser (`onInspect`; "Inspect the N matching files" under a name filter);
  - `RemoteFilesDialog`;
  - the terminal's `inspect` message (`ServerPanel` → `SidePanel` → the `inspecting` window, `dialogs.ts`; a list of `targets` stepped through with Previous and Next file, D129).
- Copy XYZ copies the structure shown with `geometryToXyz` and `copiedComment` (D130). "Import this file" passes `ImportDialog` an `inspection`, whose copy App closes when that import ends.

## Scan editor (D135, A80)

- `ParsedStep.scan_coordinates` holds the coordinates a scan drives as the file names them (Gaussian's parameter table or ModRedundant S line, ORCA's `%geom Scan`, atoms from 1).
- `services/scan_editor.py`:
  - reads a file's scans (`scans_of`: each step with a scan and two or more converged points, `_points` by D125; the coordinate from the file, else `find_coordinate`; `_level` the fields compared, with ChkBasis not compared);
  - places a scan the right way round where it meets the path (`place`, `chain` from the start that joins the most, skipping a scan that `_turns_back`);
  - `join`s pieces (`Piece(scan, first, last)`, reversed when last < first) into frames fitted onto the one before, with the checks (`Mark`s) and the saved text (`file_text`, header `HEADER`; `read_joined` reads it back as one scan).
- `inspection.parse_text` and `read_text_of` are shared with Inspect.
- Routes `/api/scan-editor` in `api/scan_editor.py` (`ScanEditors` in `app.state`, closed on shutdown). Targets on this computer, on a server (copied as Inspect does) or an imported calculation's stored copy. Page only, quiet in `live.QUIET`, not MCP tools.
- Frontend `components/ScanEditor.tsx` (list, `ScanChart`, strip, player; undo and redo of the pieces), opened from App's `openScanEditor`: header and start page buttons, `ImportDialog`'s `onScanEditor` through `FileBrowser`'s `matching`, `InspectWindow`'s `onScanEditor`, and the `OpenScanEditor` context that `Displays` provides for the step movie. Its player is `FramePlayer`.

### Finer scans, crossings and comparing (D136)

- `finer_offers`/`replace` (a finer scan over the path's frames, `between` a stretch), `crossings`/`cut_at_crossing`, `compare` and `match_atoms` (`atom_matching.match` at the best-fitting ends, else `_by_distances`).
- `_same` also compares the scanned coordinates; `_points` stops where the scan's point numbers restart (`Scan.restarted`).
- Routes `/path` (`replace`, `between`, `crossing`), `/compare`, `/scans/{key}/match`.

### Importing a joined scan (D137)

- `parsers/joined.py` reads the saved file for the import (`imports.read_file`, route `joined.ROUTE`, `ParsedStep.basis_fingerprints` named by `levels.find_basis` in `_resolve_level`, else a blocker).
- `trajectory.is_scan_path` (and `is_joined_scan`) and `scan_edges.has_scan_path` count it as a scan path; `energies.NodeEnergies` leaves it out; `PathOnEdge.program` names the chip.
- The editor's Import… goes through `ImportRequest.pathEdge` (`appMenus.tsx`; App holds the request) to `ImportDialog`'s `pathEdge` (options `path_edge_id`, `on_edge_only`), the editor `hidden` meanwhile.

### From a server (D138)

- The `scans FILE` command, refresh and save to the server: see "SSH servers such as Saga".

## IRC of a TS node (D131, A76)

### Records and import

- `Calculation.irc_part` ("path", "end_opt", "end_freq") and `irc_direction` (migration 0021) mark a TS node's IRC parts.
- `Node.calculations` leaves them out (`Node.irc_calculations` holds them), so nothing that reads a node's calculations sees them. `nodes.calculation_count(..., own=True)` is the count the panel shows.
- `nodes.calculation_counts` gives every node's in one query. `GET /api/canvas`, `/api/nodes` and the overview load nodes with `list_nodes(with_calculations=True)` and read `thermo_settings.settings` once, so they ask a fixed number of queries whatever the number of nodes (`tests/test_canvas_queries.py`).
- The Gaussian parser reads an IRC step's points (`_IrcReader`: CURRENT STRUCTURE, else the last structure before "Point Number"; the checkpoint's TS put first) into `ParsedStep.irc` (`IrcRun`, `IrcPoint`).
- `imports._plan_irc` (`_IrcPlanner`)/`_commit_irc` import a file as parts when `ImportOptions.irc_part` is set (`Plan.kind == "irc"`; `_irc_basis` gives a ChkBasis file the TS optimization's basis set).

### Reading it back

- `services/irc.py` reads the parts back from the copies (`read`: runs per direction, continuation and replacement, the mass-weighted distance after `geometry.place` onto the TS, end-point energies relative to the TS node, H/G/G_qh corrections read by `energies.correction_of` as for a node; `summary`; `remove` is `import_undo` of the file).
- Routes `/api/nodes/{id}/irc`, `/irc/summary` and `DELETE /irc/files/{source_file_id}` in `api/irc.py`. `get_irc` is the MCP read tool (`structures=true` adds each point's coordinates).
- Connection check (D132, A77): `irc.read` judges each end (its optimization, else the last point) against `_neighbours` (nodes on edges touching the TS or its group) by the bonds among `pathtools.active_atoms`, and sets `Side.connection` and `Side.same_as` (`imports._duplicates`). `_left_side` puts the end reaching an incoming edge's node on the left (points reversed and negated).
- `irc.make_node` (POST `/irc/{direction}/node`) re-imports the end point's files as a new node.
- `components/IrcWindow.tsx` is the window (slots, `IrcChart`, `FramePlayer`, energies table; imports through `ImportDialog`'s `irc` prop), opened by IRC… in `NodeInspector`.

### ORCA (D133, A78)

- `orca._read_irc` reads an IRC step's directions and endings from the output and its points from the forward and backward trajectories it names, through `parse`'s `companion` (`imports.beside(folder)`: the folder it was picked in, or the copy's folder in `trajectory._read`).
- `IrcRun.files` holds their contents, which `_commit_irc` copies beside the output; `IrcRun.missing` the absent ones, which block the import.

### Routing (D134, A79)

- `imports.plan` gives a file with an IRC `Plan.irc_targets` (`imports.irc_targets`: TS nodes its TS point fits within the duplicate tolerance) and a blocker. The import dialog's "Add to the IRC of …" re-previews with `irc_part`.
- `batch_import` orders IRC files last and imports each with `irc_part="path"` into its TS (row `kind`/`match` "irc", `how` "irc"); a row's target "node:" or "file:" (the node another file makes, `_BatchRun._made_by_file`, A189) is "chosen".
- `api/remote._with_trajectories` copies an ORCA IRC's trajectories down beside it (`orca.irc_trajectories`). The IRC window's "From <server>…" opens `RemoteFilesDialog` with `purpose` (one file, no batch).
- Tests: `tests/gaussian_text.irc` and `end_point_opt_freq`, and ORCA's sample in `tests/fixtures/orca/irc/`; Jonas's own IRC files are never committed.

## Edit structure window (D139, A84)

### Tools and routes

- `services/builder.py` holds the tools on a `Structure`: rows, plus the user's `added` and `removed` bonds on top of the 3D view's rule (`atom_matching.bonds`), which only decide which atoms move together and are never saved.
  - `sides`: the atoms reached from an end without passing the picked atom next to it; joined sides fall back to the end atom and its terminal atoms.
  - `set_distance`/`set_angle`/`set_dihedral` (IUPAC sign, as `chem.ts` and `pathtools`), `rotate_about`, `set_bond`, `change_element`, `delete`, `add_atom` (`_free_direction`), `replace_with_fragment` (`FRAGMENTS`), `add_molecule` (`MOLECULES` or a node's rows), `electrons_note`.
- Routes `/api/builder` in `api/builder.py` store nothing (quiet in `live.QUIET`; the window's own, except `/run` and `/check`, D144).
- The window saves through `PUT /api/nodes/{id}/geometry`, whose `new_node` always derives.
- `components/StructureEditor.tsx` is the window (picks, undo and redo, `Viewer3D`'s `keepView`), opened by XyzEditor's "Edit in 3D…" (`NodeInspector`'s `onEditStructure`, the `editingNode` window).

### Holds and Minimize (D140, A85)

- `Structure.changed`: atoms changed in the window, kept by every tool and renumbered by `delete`.
- `Structure.holds` (`Hold`: one atom frozen, or 2 to 4 atoms held at a value; `freeze`, `hold`, `release`); a set coordinate moves its hold.
- `services/minimize.py` is RDKit's UFF with bond orders found per ligand without the metals (`_molecule`, `_bonds` dropping bonds past an atom's `VALENCE`). Metals are held in shape by restraints (`_hold_metals`; a bond the user added to a metal at the radii sum), holds become restraints and frozen atoms are fixed. It moves `_near` (two bonds round the changed atoms) or everything (fitted back). It is the `minimize` tool of `/api/builder/edit`.

### Minimize again stays put (D145, A90)

- `Structure.minimized_from` (set by Minimize, dropped by `Structure.but` with new rows) gives the bonds, the metals' shape and their clearance (`_clear_metals`, always on), so the next run starts at the same minimum. The window carries it as `minimized_from`.

### Relax metals (D146, A91)

- `minimize.MAIN_GROUP` joins `TYPED` (held where `_typed` fails). `minimize(..., relax=True)` calls `_relax_metals`.
- Its targets come from `services/metal_shapes.py`: `UFF` radii and electronegativities as RDKit carries them, `bond_length`, `bond_order`, `nearest_shape` over `SHAPES`, `relaxed`. A metal it returns None for is held.
- `Structure.minimized_metals` says which mode `minimized_from` belongs to. The window's "Metals" radios and `metals` on `/api/builder/edit` and `build_structure`.

### From nothing and SMILES (D141, A86)

- `add_atom` with nothing picked puts a lone atom; `add_hydrogens` (`USUAL_BONDS`).
- `services/smiles.py` (`build`: RDKit ETKDG from `SEED`, MMFF or UFF; `as_fragment` for a SMILES with one `*`).
- The `smiles` and `hydrogens` tools, and `fragment` with `smiles`.

### Flip (D166)

- `builder.flip` (Flip in the window with three atoms picked, and the `flip` step with `ignore_bonds`) swaps atoms 1 and 2 by 180° about the line from their middle towards atom 3.
- `flip_plan` finds what turns and the tie (an atom bonded to 3 off the fragment's side, `FRAGMENT_SIDE`), which `/describe` returns as `flip` for the window's tick boxes.

### Measurements (D151)

- `services/measurements.py` (`table`: rows with `source_of`, the D100 optimization; numbering by `atom_matching.match` to a reference or `Finder`'s SMARTS on `minimize._molecule`; `_summaries`, dihedrals by `_round_mean`).
- `POST /api/measurements` in `api/measurements.py` (MCP read tool `measure_nodes`, quiet in `live.QUIET`).

## Ketcher drawer (D142, A87)

- `components/KetcherDrawer.tsx` is Ketcher (`ketcher-react` with `ketcher-standalone`'s `binaryWasm` build, Indigo as WebAssembly in the page).
  - Imported lazily by `StructureEditor.tsx`, so neither the main bundle nor the read-only copy carries it.
  - `ketcherGlobals.ts` gives it Node's `global` and the `events` package its EventEmitter.
  - `BUTTONS` hides its 3D view, reactions, shapes and text. It sets `window.ketcher`, which the UI test uses.
- Draw… in the window's "Add a molecule" opens it over the window; the drawing is kept as KET while the window is open.
- Convert to 3D is the `drawing` tool of `/api/builder/edit` (`molfile`): `smiles.from_molfile` reads the MOL file (an attachment point, `M  APO`, or an `R#`/`*` atom makes a fragment) and shares `smiles._built` with SMILES. `smiles._metal_bonds` sets every bond to a metal to the radii sum (`builder.set_distance`, ligand side) and Minimizes everything. With a metal, `smiles._metal_limits` first tightens RDKit's distance bounds (metal bonds at the radii sum, other atoms kept off the metal, ligand atoms at least 75° apart), and `smiles._coordinates` tries up to `TRIES` seeds until the 3D view finds only the drawn bonds (T-BLD-23).
- The shape drawn round a metal (D142f): `read_drawing` keeps each atom's 2D place (`drawn_x`, `drawn_y`); `_metal_shape` reads trans pairs from it (`TRANS`) and gives each bond an octahedron corner (`_corners`); `_placed` moves each single-donor ligand onto its corner (`_face_metal`, `_clear`); `minimize.minimize(..., clear=True)` keeps unbonded atoms off the metal.

## Draw from this structure (D143, A88)

- `services/redraw.py`. `to_drawing` (route `POST /api/builder/drawing`) draws the structure as `minimize._molecule` sees it: `_drawable` (neutral ligands dative to the metal, anionic ones plain), `_radicals` for missing H, `_layout` picks RDKit or CoordGen, `_no_valence` drops a metal's VAL, which Ketcher would fill with H.
- The `redraw` tool (`from_drawing`) matches the drawing back by MCS piece by piece (`_match`, on `queryMol`), keeps matched atoms and their H (`_changed`), embeds new atoms with the matched ones round them held (`_region`, `_embed`), deletes the rest and Minimizes.
- The window's "Draw from this structure…" opens `KetcherDrawer` on it (`drawing` state `{molfile}`).

## Calculations on this computer (D213–D220, FR-LOC)

### Tools install, g-xTB and MACE (D213, D216, D237)

- `local_tools.py` keeps the tools folder (`tools_dir()`: the data dir's `tools/`, or `<config>/tools` under `CHEMBOOK3D_CONFIG_DIR`, or `CHEMBOOK3D_TOOLS_DIR`).
- It downloads micromamba (`MICROMAMBA_URL`, `MICROMAMBA_SHA256`) and builds `env-new/` from `assets/local-tools/<platform>.txt` (explicit conda-forge list with MD5s, made by `scripts/make_local_tools_lock.py`), checks it (`check`), writes `env/chembook3d-tools.json` and swaps it in.
- `Installer` runs that in a thread (`app.state.local_tools`, held in `Lifetime.holds` so a launched app waits for it). `python -m chembook3d.local_tools install` does it without the app (CI).
- g-xTB (D216) is a second install (`install_gxtb`, `Installer("gxtb")`, `GXTB` pins per platform, `gxtb_binary`), offered as the method `gxtb` once there (`install-gxtb` for CI).
- MACE-OMOL-0 (D237) is a third install (`install_mace`, `Installer("mace")`, which needs `accept`): its own environment in `mace/env` from `assets/local-tools/mace-<platform>.txt` plus pip's `mace-wheels.txt` (both made by `scripts/make_local_tools_lock.py --mace`), the model `MACE_MODEL_FILE` beside it (`MACE_MODEL_SHA256`), checked by `MACE_CHECK`. `MACE_METHODS` run with `mace_python()` (`worker_python(method)`); `install-mace --accept-licence` for CI (job "MACE tools").
- CREST (D318): conda-forge `crest` in the Linux lock file only; `crest_status` is the tools' status's `crest` (see "CREST conformer search").
- `local.json` there holds cores and memory (`resources`).

### Jobs and the worker

- `local_jobs.py` writes `local-jobs/<id>/job.json` and copies `local_worker.py` there as `worker.py`. `_spawn` starts it detached (new session on Linux; `DETACHED_PROCESS`, breakaway from uv's job object on Windows) with the environment's PATH, thread counts and `PSI_SCRATCH`.
- `job_status` reads `progress.json` (heartbeat every 5 s, alive for `ALIVE_S`, or longer while the worker's own process runs: `_worker_process`, D241, since Psi4's long steps hold up the heartbeat thread), `result.json` and `cancel`. `cancel` writes the `cancel` file (a worker still starting stops at it) and, while `_alive` holds, kills the process and removes its `scratch/` and `gxtb-run/`.
- `estimate` gives each method's time for a structure from `TIMING` (70 atoms, 4 cores) or this computer's own seconds per step (`calibrate` after each import, kept in `local.json` by `local_tools.save_calibration`).
- D258: `create_job`'s `start` (`Start`, made by `start_at` for one of the node's geometries, or by `api/local._start` from `xyz` or `build_id`) runs the job from that structure, checked by `check_start` (the node's atoms in order, its charge and multiplicity) and recorded as `job.json` `start`; `RefineDialog`'s Start from.
- D261: `create_fix_mode` (`fix_method` matches the calculation's level to a `FREQUENCY_METHODS` method) writes `job.json` `fix_mode` (the lowest imaginary mode, `FIX_SHIFTS`) with `replace`; the worker's `fix_mode` runs the tries (each a `GeometricOptimizer.separate_run_from` with its own frames and files, then `frequencies_at`) and keeps one. Route `POST /api/local/fix-mode`, MCP `start_local_fix_mode`; `FixImaginaryMode` in `CalculationList.tsx`, `fixModeText` in `localJobs.ts` for Local jobs.
- `import_result` imports `result.json` onto the job's node with `imports.commit` (parser `parsers/local_result.py`, recognised first in `imports.read_file`).
- `local_worker.py` runs only in the tools' Python (stdlib, numpy, geomeTRIC, tblite, Psi4): the queue lock (`Queue`, `local-jobs.lock` in the tools folder); `make_calculator` per method from `_engine`: `stub`/`stub-low`/`stub-saddle` for tests, `gfn2`, `gxtb` (runs xtb, `read_xtb_gradient`), `b97-3c`, `r2scan-3c`, `mace-omol` (`_mace`, D237; `mace-stub` in tests). Psi4 reads the last step's orbitals as its guess. `run_s` in the result is the time computing, without the wait for the lock.
- The worker's `run` reads as its steps: `JobRun` (job.json, the progress, the result), the queue, `compute` by the job's kind (`compute_single_point`, `compute_conformer_search`, `compute_ts_guess`, `compute_optimization`), `JobRun.finish` (result.json). `Recorder` keeps the frames, energies and criteria and their files. `GeometricOptimizer` runs geomeTRIC (`run`, `run_from`, `separate_run_from`) for `compute_optimization` and the jobs of several optimizations (`compute_relaxed_scan`, `compute_scan_path`, `compute_fix_mode`, `compute_follow_mode`).
- geomeTRIC's custom `Engine` (`geometric_engine`); constraints as geomeTRIC's `$freeze`/`$set` text (`read_constraints`).

### TS guess between two structures (D238)

- `local_jobs.create_ts_guess` (route `POST /api/local/ts-guess`, MCP `start_local_ts_guess`) plans with `scan_path.plan` (ends, atom match, charge) and writes a job of kind `ts_guess` (`TS_GUESS`): the start's coordinates, the end's renumbered in `job["ts_guess"]["end"]`, the reacting atoms from the bonds that form or break. `ts_guess_estimate` (in the tools' status as `ts_guess`).
- `local_worker.ts_guess`: Sella minima of both ends, `aligned`, the IDPP band (`ase.mep.NEB.interpolate("idpp")`) scored and checked by `humps`, Sella `order=1` from its top (`engine_calculator` wraps the method), `partial_mode_check` over the reacting atoms and the atoms up to `REGION_BONDS` bonds from them (`bonded`), modes from `SPURIOUS_CM`. D244: `changed_bonds` flags an end whose minimum changed its bonds, and that end keeps the node's coordinates (`ends[...]['kept_node']`).
- `_import_ts_guess` imports the saddle as a new TS node halfway between the ends, with `ts_guess_notes`.
- D283: `ts_id` (MCP and route) names a TS node instead of the ends: `scan_path.ts_sides` finds the structures on its two sides and `scan_path.plan(..., through=)` checks each is joined to it (same atoms, no species); `_same_numbering` sets `ts_guess.into_ts`, and `_import_ts_guess` then imports onto that node (`target_node_id`: its geometry while it has no calculations, else a derived node), with `ts_guess_notes` on the calculation (`_note_calculations`); a corrected frame goes beside it.
- D242: `parsers/local_result.mode_check_of` reads the saddle's `ts_guess.mode_check` onto the optimization step (`ParsedStep.mode_check`), stored as `CalculationResult.mode_check` (migration 0034), never as frequencies. `ResultOut.mode_check` (`ModeCheckOut`, without the mode) and `modeCheckText` (`localJobs.ts`) show it in the calculation's record; `/calculations/{id}/modes` gives its one mode, so `Vibrations.tsx` and the read-only copy (`api/snapshot.py`) animate it. The corrected frame's `corrected.json` drops it.
- D239's correction (`job["ts_guess"]["correct"]`: `pbe`, or `stub` for the test engine): `local_worker.ts_correction` holds `forming_bond` at `CORRECT_FRAMES` lengths (ASE `FixBondLength`, BFGS) with `correction_single_point` (Psi4 `pbe-d3mbj`, def2-SVP), and `pick_frame` picks the highest with its warnings (D244: `CLEAR_KCAL`); `_import_ts_guess` writes the picked frame to `corrected.json` and imports it as a second node (`correction_notes`, `imported.corrected_node_id`).
- `components/TsGuessDialog.tsx` (selection action `ts-guess` in `panelActions.ts`, shown in `PathwayInspectors.tsx`); Local jobs shows `tsGuessText` (`localJobs.ts`).
- Tests: `tests/test_local_ts_guess.py` (the `stub-saddle` double well; ASE and Sella are dev dependencies), `e2e/local-jobs.spec.ts`.

### Following a TS's mode (D263c, A184, A188)

- `local_jobs.create_follow_mode` (route `POST /api/local/follow-mode`, MCP `start_local_follow_mode`; `_follow_calculation` picks the node's frequency job at its geometry with one imaginary frequency, else the lowest) writes a job of kind `follow_mode` (`FOLLOW_MODE`) through `create_job(follow_mode=...)`: the frequency calculation's structure as `start` (no `check_start`: nothing is imported), `job.json` `follow_mode` {calculation_id, level, ts_node_id, ts_label, wavenumber, mode, shift `FOLLOW_SHIFT` (0.4 Å), steps `FOLLOW_STEPS` (60, A188), folder}; methods `FOLLOW_METHODS` (`FOLLOW_TEST_METHODS` in tests); the estimate counts 2 × steps.
- `local_worker.follow_mode` displaces + then − and relaxes each with the shared `GeometricOptimizer.separate_run_from` (geomeTRIC's `maxiter` set to the steps); each end goes in `result.json` `follow_mode.ends` (frames, energies, criteria, coordinates, cycles, converged) and, as it ends, in `follow-ends.jsonl` (`FOLLOW_ENDS`) for a running job's Inspect. In tests `stub-saddle` puts its double well's top at the TS with wells `FOLLOW_WIDTH` either side.
- Never imported: `job_status` sets `nothing_to_import` (so `importable` is false) and `_import_result` refuses it. `parsers/local_result._follow_mode` reads each end as its own optimization step (`_relaxation`) for Inspect.
- `services/follow_mode.py`: `ends` (route `GET /api/local/jobs/{id}/ends`, MCP `get_follow_mode_ends`): per end the bonds against the TS (`compare` with `count_weak`), `side` and `returned_to_ts` (`_mode`, `structure_compare._side` on the job's mode; at the TS it matches nothing, `near_ts`), `matches` among the nodes (`_node_candidates`: the TS followed and A186's `HELD` left out; TS nodes `_is_ts` go to `ts_matches`) and `files` of the job's folder (`_file_candidates`, kept in `_FILES` while `_signature` holds; `_read_files` through `folder_survey.final_structures`, whose `Final.role` marks a TS's files and so its structure's) by `structure_compare.end_match` (Match atoms with `enough`), pruned by formula, charge and multiplicity, `signature`/`lower_bound` and `_bond_counts`; `_verdict` (`outcome` links, one_end, none, ambiguous, same_structure or returned; `verdict`, `confidence`, `flags`). `make_node` (route `POST /api/local/jobs/{id}/ends/{end}/node`, MCP `make_node_from_end`): a planned minimum beside the TS (`NODE_DX`, `NODE_DY`) tagged `mode-follow` (`TAG`), refused when the end matches a node unless `anyway`; `job.json` `made` keeps it (`made_calculations` its calculation ids). D319: a converged end is imported from the job's `result.json` by `_import_end` (`imports.Staging` and `imports.commit` with `ImportOptions.step` = the end's step, `duplicate_action="new"`; only that step's geometry is the node's, so the other end's step stays in the preview), as one optimization at the job's level through `parsers/local_result._follow_mode`; an end that did not converge is coordinates only. A node `made` for that end that has no calculations (made before D319) takes the import as `target_node_id` when asked again. `CalculationOut.mode_follow_end` (`api/routes.py`, from `local_result.mode_follow_end(route)`, which shares `RELAXATION_TEXT` with the writer) gives the "Mode-follow end" badge in `CalculationList.tsx`.
- Frontend: `followModeText` in `localJobs.ts` (Local jobs fetches `api.followModeEnds` for finished ones in `LocalJobsDialog.tsx`); `awaitingLocalImport` skips `nothing_to_import`.
- Tests: `tests/test_local_follow_mode.py` (T-LOC-51 to T-LOC-55), `frontend/tests/local-jobs.test.mjs`.

### Single points (D240)

- `local_jobs.create_single_points` (route `POST /api/local/single-points`, MCP `start_local_single_points`) writes one job of kind `single_point` (`SINGLE_POINT`, method `psi4-sp`, `stub-sp` in tests) per node, with its level from `SP_LEVELS` (`sp_levels()`, `SP_DEFAULT`) in `job["single_point"]`; the jobs queue through the lock. `sp_estimate` (`SP_LEVELS[...]["seconds"]`, calibrated per level as `sp:<level>` by `calibrate` from the worker's `run_s`); `sp_levels_status` is the tools' status's `single_point_levels`.
- `local_worker.single_point_energy` (Psi4 through `psi4_single_point`, which D239's `correction_single_point` uses too; a level may set `scf_type`, run without `df_scf_guess`; ωB97M-V was dropped, D240); the result carries `single_point`.
- `parsers/local_result._single_point` reads it as one single-point step (method, dispersion, basis from the level), so `imports.commit` gives it the node's optimization as its geometry level (FR-CALC-04).
- `components/SinglePointDialog.tsx`, opened from the node menu, the inspector's ⋯ menu, the selection action and the group action `single-point` (`panelActions.singlePointNodes`).
- Tests: `tests/test_local_single_points.py` (every level with real Psi4 under `CHEMBOOK3D_REAL_TOOLS=1`), `e2e/local-jobs.spec.ts`.

### ONIOM (D214)

- `services/oniom.py` suggests the DFT core (`suggest`, `close`) and checks it with its link atoms (`build` → `Core`).
- `local_jobs.LAYERED` names each layered method's high and low engine. `create_job` stores `oniom` {core, links, high, low} in `job.json` and puts the core's size in the level.
- In the worker, `oniom()` runs over three engines, with `model_coordinates` placing the link hydrogens.

### TS search and frequencies (D215, D217)

- A TS search (`job.json` `transition`) hands geomeTRIC a `numerical_hessian` of the `ts_hessian` engine (GFN2-xTB; `stub-saddle` in tests) as `hessian.txt` and checks the result with `mode_check` (`result.json` `ts_check`). D318a, T-LOC-64: the second method is always named: `create_job` writes `ts_hessian_label` (`local_jobs.ts_hessian_label`: GFN2-xTB for a DFT or ONIOM search) and `ts_check_label` (the job's own level when its same-level frequencies run) into job.json, `job_status` (also for older jobs) and the result's `ts_hessian`; `localJobs.tsMethodsText` shows them in Local jobs, and `parsers/local_result` puts them in the imported calculation's route ("starting Hessian GFN2-xTB, TS check GFN2-xTB"). The Refine dialog names it too (D215). The final check keeps its `mode`, which `job_status` sends with `final_xyz`.
- Frequencies at the result (`job.json` `frequencies`, set by `create_job` for `local_jobs.FREQUENCY_METHODS`; `OWN_HESSIAN` methods start a TS search from their own Hessian) are `harmonic` of the job's own engine's `numerical_hessian` (`result.json` `frequencies`).
- `parsers/local_result.frequency_step` imports them as a second, frequency step (`rotor` gives the mass and rotational temperatures).

### Scans and the 2D grid (D218, D219)

- A relaxed scan (`job.json` `scan` {coordinates, points}, checked by `local_jobs.check_scan`) runs one optimization per point of `scan_values` (`result.json` `scan.points`, `frame_points`).
- `parsers/local_result._scan` reads it as a relaxed scan; `_import_result` imports it as a new node (`scan_name`, `SCAN_OFFSET`).
- The dialog's Scan section is read by `readScan`, and a finished one told by `scanText` in `localJobs.ts`.
- A 2D grid (`scan.grid`, `local_jobs.GRID_METHODS`, `_check_grid`) runs in `local_worker.grid_cells` order. The parser sets `ParsedStep.scan_grid`, which `trajectory.Steps.grid` and the steps API carry to `components/SurfaceMap.tsx` in `StepMovie` (colours by `display.ramp`, shared with the steric maps). `scan_editor.scans_of` skips it.

### Live Inspect (D220)

- The worker's `record_criteria` wraps geomeTRIC's `Optimizer.evaluateStep` and writes each step's five criteria to `criteria.jsonl` (and `result.json` `criteria`).
- `local_jobs.inspect_data` gives the result, or for a running job trajectory.xyz's whole frames (`_trajectory`) and `_criteria` in the result's form with state `local_result.RUNNING`. It is read by `local_result.parse_data` (criteria into `ParsedStep.geometry_criteria`, so the step movie shows them too) and `inspection.of_parsed`. Local jobs' Inspect opens it (see Inspect window).
- A scan's frames carry `point P` in their comment, and each finished point is appended to `scan-points.jsonl`. A running grid gets every cell (`grid_cells`), so `SurfaceMap` fills in (`pending` cells left empty).
- `local_jobs.scf_progress` reads the end of psi4.out for the SCF of the DFT/ONIOM step in progress (`progress.scf`, told by `localStatusText`).

### Routes, frontend and tests

- Routes in `api/local.py`: `GET /api/local/tools` is the MCP read tool `get_local_tools` (D222; installing and `PUT` stay the page's own); jobs are MCP tools `*_local_*` (`_scan` fills a scanned coordinate's missing start from the node's structure, D222); `POST /api/local/core` is `check_local_core`, which also gives `mode_atoms` from `local_jobs.mode_atoms`.
- `localToolsSection.tsx` (the Settings section) and `components/LocalTools.tsx` (`MaceControl`: the licence tick, D237).
- `components/RefineDialog.tsx` (node menu and the panel's ⋯ menu): the ONIOM core editor with its 3D view in `components/RefineCore.tsx`; constraints read by `readConstraints`, and D165's earlier ones by `heldBefore` in `localJobs.ts`.
- `components/LocalJobsDialog.tsx` (canvas toolbar, palette; Show mode animates the final TS check's mode, D217).
- `localJobs.ts` (`tsCheckText`, `progressText`; `useLocalJobs`: reads every 3 s while a job runs, else every minute, and imports finished results).
- Tests: `tests/test_local_jobs.py`, `tests/test_local_oniom.py`, `tests/test_local_ts.py`, `tests/test_local_gxtb.py`, `tests/test_local_mace.py` (stub method with the test's Python via `CHEMBOOK3D_LOCAL_PYTHON` and `CHEMBOOK3D_LOCAL_STUB`; the real tools with `CHEMBOOK3D_REAL_TOOLS=1`, CI job "Local tools"), `e2e/local-jobs.spec.ts` (the stub waits `CHEMBOOK3D_LOCAL_STUB_DELAY` = 0.15 s per energy; a test that must see its job running sends `stub_delay_s` with the start request, honoured for test methods only).

## Cloud calculation jobs (D93, A40)

- D318c: the only new cloud job is a CREST conformer search. `cloud_jobs.create_job` refuses anything whose `extra["kind"]` is not `conformer_search` with `ONLY_CONFORMER_SEARCH` (what to use instead); `POST /api/jobs` (MCP `create_cloud_job`, kept so Claude gets the reason) always refuses with it. `start_job` refuses a job of another kind (made before D318) with `OLD_JOB_NOT_STARTED`, and `job_status` gives `start_refused` (None for a conformer search) which `CloudJobsDialog.tsx` shows with a disabled Start. Old jobs stay listed and `fetch_results`/`scan_path.import_result` still work on them; `tests/old_cloud_jobs.py` writes one on disk for tests.
- `cloud_jobs.py` writes `jobs/<date>-<name>/` (`job.md`, `job.json`, `inputs/`), commits only that folder and the cloud files of `cloud_templates.py`, and pushes. The cloud files: `.claude/settings.json` SessionStart hook, `.claude/chembook3d/setup-tools.sh` installing pinned xtb and crest, `.claude/CLAUDE.md` with the rules the cloud session follows (the conformer search only). `pathtools.py` is no longer written into the repository.
- It runs `claude --cloud` in a `claude_panel.Terminal` (it refuses without a TTY; `--permission-mode auto`).
- `Launcher` reads the session id and link from the screen and answers no questions. A launch whose screen stays still is `waiting`; the Claude panel shows its screen through `GET /api/claude/launches` and the `/api/claude/launch-view` WebSocket (`components/LaunchQuestion.tsx`), so the user answers there.
- The cloud instructions name the repository's https address (`cloud_templates.github_https`) because an uploaded folder has no origin. `send_message` passes Claude's message to `claude -p --cloud <session>` on its input.
- Results are found as `jobs/<id>/result.json` on any branch (`_results_on_branches` and `_read_results`: one `for-each-ref` and one `cat-file --batch-check`, then one `cat-file --batch`, for every job at once). `job_statuses` lists them with these, so `GET /api/jobs?detail=true` costs a few git calls whatever the number of jobs and branches. Only `outputs/` and `result.json` are copied back.
- The open investigation's check for finished scan paths of jobs made before D318 (`cloudJobs.ts`) never starts while the last is still going.
- Routes in `api/jobs.py` (quiet for the change counter, refused from foreign origins); MCP tools `*_cloud_job*` in `mcp_tools.py`; the hand-off steps in the panel's CLAUDE.md (`claude_panel.NOTEBOOK_GUIDE`, CREST conformer search only since D318).
- Tests use `tests/fake_claude_cloud.py` and a local bare repository; `test_cloud_jobs.new_job` makes a conformer search draft.

## CREST conformer search (D318d, A233, FR-LOC-26, FR-CLOUD-16)

- `services/conformer_search.py`: the choices both places share (`check` → `Choices`: level `gfn2`/`gxtb`, window 6 kcal/mol default, charge and multiplicity from the node, parity checked) and `solvent_for` (the node's latest calculation's implicit solvent through `scan_path.SOLVENT_NAMES`/`ALPB_SOLVENTS`; one ALPB lacks, or none, is gas phase and the note says so; g-xTB is always gas phase). `cloud_brief`/`create_cloud_job` write the D93 job.
- `api/conformer_search.py`: `GET /api/conformer-search/plan` (MCP `plan_conformer_search`: per level the solvent and whether it runs here and why not; per place available or the reason, the cloud's missing needs named as `cloud_jobs.start_job` names them) and `POST /api/conformer-search` (MCP `start_conformer_search`: `where` local or cloud). `GET /api/local/jobs/{id}/ensemble` and `GET /api/jobs/{id}/ensemble` serve `crest_conformers.xyz` to the page (left out of the MCP tools: Claude imports `ensemble_path`).
- Local: `local_tools.crest_binary`/`crest_status` (also `crest` in the tools' status; `on_windows` is what tests patch; `CREST_GXTB_BLOCKED` greys g-xTB with a reason if a release crashes with it, A233-4; `CHEMBOOK3D_CREST` is the tests' stand-in). CREST is in `assets/local-tools/linux-64.txt` only (`PLATFORM_SPECS` in `scripts/make_local_tools_lock.py`); a tools environment installed before that has no `crest` until the tools are updated, and the status says so. `local_jobs.create_conformer_search` writes a job of kind `conformer_search` (`method` `crest`); `job_status` marks it `nothing_to_import` (never imported by itself) and gives `ensemble_path`. `local_worker.run_crest` runs `crest start.xyz` in `crest/` (`crest_command`: `--gfn2 [--alpb s]` or `--input gxtb.toml`, `--chrg`, `--uhf` multiplicity − 1, `--ewin`, `-T` cores; `OPENBLAS_NUM_THREADS=1`), sets the progress phase from CREST's headings (`crest_phase`), stops it on cancel and keeps `crest_conformers.xyz`, `crest.energies`, `crest.out`.
- Cloud: a D93 job of kind `conformer_search` (job.json holds the choices and `needs_gxtb`); `cloud_templates.SETUP_TEXT` installs xTB and CREST and, when a job in `jobs/` has `"needs_gxtb": true`, the pinned g-xTB build (`GXTB_*` from `local_tools.GXTB`, exported as `GXTB_XTB`).
- Frontend: `components/ConformerSearchDialog.tsx` (node menu and the inspector's ⋯ menu); Local jobs' and Cloud jobs' "Open ensemble" (`LocalJobsDialog`, `CloudJobsDialog`) go through `App.openEnsemble` to `ImportDialog`'s `ensemble` prop (method, charge, multiplicity preset), the CREST import preview (FR-IMP-10).
- Tests: `tests/test_conformer_search.py` (T-LOC-63, stand-in `tests/fake_crest.py`), `tests/test_cloud_jobs.py` (T-CLOUD-11), `e2e/refine-local.spec.ts` (T-UI-128's conformer half).

## Scan path job (D114, A60)

### Ends, atoms and the job

- `services/scan_path.py` resolves the ends (a group stands for its representative or a chosen member; an edge through a member's group counts), checks them and matches atoms (D113).
- It suggests the coordinates to hold at a TS end: the imaginary mode, else the guess's partial bonds for the user to tick.
- Since D318c it writes no cloud job (the brief `INSTRUCTIONS`, `create_job` and `POST /api/scan-paths` are gone); a job made before is a D93 job with `kind: "scan_path"` and `scan_path` (ends, edge) in job.json, which `import_result` still reads.
- `pathtools.py` (standard library only; atoms from 1 everywhere, dihedrals in xTB's and IUPAC's sign as `chem.ts`; commands diff, rmsd, measure, frames, trace, pathfinder, join, check, mode, displace) is the local recipe's gate (copied beside `worker.py`); it is no longer written into the investigation's repository (D318c), and is tested against the app.
- Routes `POST /api/scan-paths/plan` (MCP read tool `plan_scan_path`) and `POST /api/scan-paths/local` in `api/scan_paths.py`; the cloud send `POST /api/scan-paths` is removed. `components/ScanPathDialog.tsx`, opened by the selection inspector's "Scan path…".

### On this computer by the recipe (D297, D318b, A212, A233)

- `local_jobs.create_scan_path` (route `POST /api/scan-paths/local` in `api/scan_paths.py`, MCP `start_local_scan_path` and `send_scan_path`, D226) takes `method` gfn2 (default), gxtb or mace-omol (`SCAN_PATH_METHODS`; `stub`/`mace-stub` in tests; the folder name comes from the constant, not the request), refused with `scan_path_refusal`'s reason when not installed. It checks the plan with `scan_path.plan`, `check_held`, `check_drive` and `check_constrain` and picks the rows to drive: the user's drive rows (at most `MAX_SCAN_COORDINATES`), else the held rows, the formed and broken bonds and `pathtools.diff`'s rotations over 30° (D118; at most `RECIPE_COORDINATES`, the smallest turns left free). Constrain rows become the job's constraints, held in every strategy.
- It plans the recipe into `job.json` `recipe` (`create_job(..., scan=, scan_path=, recipe=)`, which copies `pathtools.py` beside `worker.py`): `strategies` in order (`downhill` from a TS end's `Plan.modes` mode, `concerted`, `staged` (bonds and angles, then dihedrals; only with both kinds), `reversed`, `reversed-staged`; drive `order` staged puts staged first), at most `RECIPE_STRATEGIES`; `points` a stage, `budget_s` (`RECIPE_BUDGET_S`), the renumbered `end`, `active` (`pathtools.active_atoms`), `constrain`, `estimate` (`scan_path_estimate`: up to, capped by the budget); `stub_spoil` (tests only) spoils named strategies with a jump. `job["scan"]` holds every driven coordinate; `job["scan_path"]` the ends, the edge, `driven` (each row's `why`), `left_free`, `constrain`.
- `local_worker.run_recipe` (called by `compute_scan_path`, with `RecipeSteps`' `relax`, `energy_at`, `begin_try` and `note_point`; `load_pathtools`) runs each strategy (`_downhill`: `pathtools.displace` then a free relaxation; `_stages`: one constrained optimization per point, later stages from the values reached and holding them), checks each with `pathtools.check` (`gate_summary`: numbered start to end, `problems` in words) and stops at the first that passes or the deadline (`OutOfTime` from the engine, checked between points too); else the closest is kept as missed. A try from the end is checked from there and kept reversed. `result.json`: the kept path as one frame per point in `scan` form, `recipe` (`tries`, `picked`, `strategy`, `gate`, `out_of_time`), `path` (the cloud's gate record) and `gradients` (for `calibrate`). Progress phases name the strategy, stage and point; each try clears trajectory.xyz and scan-points.jsonl for Inspect. In tests the `stub` engine pulls every distance toward the recipe's end.
- `local_jobs._import_result` imports it as a path node with `scan_path.place_between` (the edge link and the halfway place the cloud import uses) and `scan_path_notes` (method, every try with its verdict, the reasons of a missed path). `scan_edges._local_results` gives the chip the local `path` gate, as `_job_results` the cloud's.
- `GET /api/local/tools` gives `scan_path` (`scan_path_status`: each method `available`, `reason`, `estimate`; `default`, `points`, `budget_s`). The dialog (`ScanPathDialog.tsx`) runs on this computer only (D318b; no "Run with", no solvent): a Method select from `scan_path.methods` (an unavailable one disabled, its `reason` as the option's title and a line under the select), Points and the time at most from the method's `estimate` (the downhill run as it is, the stages scaled by the points), the "concerted first"/"staged first" choice as `drive_order`, and a refusal line for an edge with a species joining or leaving. It starts with `api.startLocalScanPath`; `App`'s `onLocalScanPath` refreshes Local jobs, whose list (`localJobs.ts` `recipePlanText`, `scanPathText`, `LocalJobsDialog.tsx`) shows the recipe's phase while running and the strategy imported with its pass or miss when done.
- Tests: `tests/test_local_scan_path.py` (T-LOC-61, T-LOC-62).

### The coordinates and the gate (D116, D118, D119, D196)

The cloud brief these once fed ended with D318c; the local recipe uses the same checks and the gate.

- TS mode (D116, A62): `Plan.modes` gives a TS end's imaginary mode, which the recipe's downhill try displaces along (`pathtools.displace`). `Plan.warnings` warns when no bond changes. `_notes` writes a missed gate, the conformer note and the TS check of an imported path.
- Reacting atoms (D118, A64): `pathtools.active_atoms` (two bonds out); `check(..., active)` judges the end on them (`active_end_rmsd`); `diff` gives `rotations`; `path_finder` converts `xtbpath.xyz` (kcal/mol) to Eh. `_notes` gives both RMSDs and names `outputs/feedback.md` of an old job.
- The user's own coordinates (D119, A65): `scan_path.check_drive` checks the dialog's "Drive these" rows (each row `from` and `to`, `order` together or staged). `pathtools.followed` is `check`'s `drive` report, and `pathtools._side_on` lets `diff` list the turn of an η² ligand about its metal.
- Coordinates kept fixed (D196, A131): `scan_path.check_constrain` checks the dialog's "Constrain these" rows (each row `value`, the start's by default; never a held, driven or changing bond). `pathtools.kept` is `check`'s `constrained` report (a path that lets one go is not `good`), and `_constrain_note` names them in the import notes.

### A free species joining or leaving (D120, A66, A67)

- `services/scan_species.py` reads the edge's one species in the path's direction (`on_edge`).
- It matches the side without it, put `beside` the species, to the bound side in three passes (`matched`: species heavy atoms, then complex and species apart).
- It builds the separated end (`separate`: own geometries fitted, the species pulled out along the line from what it binds to until `clearance`).
- `scan_path.plan` keeps it in `Plan.species`, `Plan.start_rows` (the path's start in the start's numbering) and `Plan.match_rows` (what the review shows). The dialog's `ScanPathSpecies.tsx` shows the structure apart. The atoms the species binds to are `loose` in `atom_matching.match` (a metal may change shape).
- The local recipe refuses such an edge (both ends need the same atoms); the cloud brief for it ended with D318c. `pathtools.check(species=, apart=)` and `_species_note` still judge and name an old job's separated end.

### Coming back (D115, A61)

- `scan_path.import_result` (an old cloud job's result, D318e; `POST /api/jobs/{id}/import-path`, MCP write tool `import_scan_path`; `again` only after its node was removed) fetches the result and imports `outputs/path.xyz` through `imports.commit` as a new node (`ImportOptions` carries `step_id`, `branch_id`, `notes`), recording `imported` or `import_error` in job.json (`cloud_jobs.update_job`).
- `GET /api/jobs?detail&refresh` fetches once for all.
- In the frontend `cloudJobs.ts` (`useScanPathImports`, mounted in `App`) checks every `CHECK_EVERY` ms, and `components/CloudJobsDialog.tsx` is the header's "Cloud jobs" list.

### Paths on edges (D121, A68, D200)

- `Node.path_edge_id` (migration 0020, in the history) is the edge a path was run on, set by the import (`ImportOptions.path_edge_id`, with `on_edge_only`) or by hand (`PUT /api/nodes/{id}/path-edge`, MCP write tool `link_scan_path`). Linked once for older cloud jobs by the repair `scan_path_edges`. `Node.on_edge_only` is layout.
- `services/scan_edges.py` holds the rules:
  - `on_edge`: the box is off the canvas: set, linked, still `changes_in_place`, no edges or group of its own;
  - `release` (called by `transitions.remove`): unlink, box back halfway;
  - `after_import`: a calculation that is not a scan path brings the box back;
  - `on_edges`: each edge's `scan_paths` (the top is `Trim.barrier`, the gate and RMSDs from the job's result.json) in `TransitionOut`, which never feed an energy. D256: the top comes from `trajectory.points_of` (each frame's energy, point and converged mark, kept per copy in `_points`) through `path_barrier` or `scan_top`, so a canvas load reads no file once a scan has been read.
- D200, A134: a Gaussian or ORCA scan imported as its own node (`trajectory.is_held_scan`/`names_scan` read D157's constraints) is linked the same way. `scan_edges.is_path` and `paths_only` take the place of `is_scan_path` and `changes_in_place` there, and `_top` measures its chip over its converged points (`trajectory.scan_top`; it has no `Trim`).
- Frontend: `pathChip` in `api.ts` is the chip `Canvas.tsx` draws (clicks go through the `PathChipClick` context: select the edge, or in the read-only copy open the path node). `components/ScanPathsOnEdge.tsx` holds the edge panel's "Scan paths" (a `StepMovie` started on `calculationId`) and the node panel's "Shown on an edge".

## SSH servers such as Saga (D122, A69)

- `prepare_saga_minimum` in `mcp_tools.py` calls `api/hpc_jobs.py`. The keeper uses
  `remote/saga_access.py` to check the enrolled directory and launch the pinned helper
  over the existing SSH connection. `remote/saga_prepare.py` is the standalone file
  the operator copies to Saga. The same helper checks scoped agent listings, byte
  reads for inspection and import, and exclusive XYZ creation. The keeper's
  `saga_file_operations` capability identifies sessions supporting this route.
  Its setup, upgrade and acceptance procedure are in 05 §9.
  `tests/test_saga_prepare.py` covers the cluster helper and `tests/test_remote.py`
  covers the agent interface, login reuse and file scopes.

- For an operator-enabled Saga minimum (FR-SSH-21), the same API stores the
  investigation's immutable input preview. `api/live.py` handles the app confirmation.
  The keeper signs the fixed request in `remote/saga_access.py`. The standalone
  helper claims the attempt, stages the verified input and records the wrapper's receipt.
  See `tests/test_saga_submission_helper.py`, `tests/test_saga_submission_transport.py`
  and the enrolled submission scenarios in `tests/test_remote.py`.

- `chembook3d saga-probe` is the user-run Q101 diagnostic. The keeper passes the
  existing session to `remote/probe.py` for a fixed, digest-checked capability query.
  See 05 §9 for the Saga procedure.

- `chembook3d saga-ts-bundle` uses `remote/saga_ts_bundle.py` on the workstation
  to verify an operator-selected archive and export a TS enrollment. The standalone
  helper's operator-only `enroll-ts` command stores the reviewed files privately.
  `prepare_saga_ts` uses the authenticated keeper and the existing app submission
  review. The site helper checks digests again when staging the receiving checkpoint.
  `enroll-ts --replace` (D270) writes the outgoing enrollment without its key as
  `ts-<attempt>.retired.json` (`saga_prepare.retire_ts`); `ts_operation` answers only
  `ts_status` for such an attempt. The keeper loads it with
  `saga_access.retired_ts_policy` (a keyless `RetiredTSPolicy`) in `keeper._saga_job`.
  Tests: `tests/test_saga_ts_helper.py`, `tests/test_saga_ts_transport.py` and the
  replaced-bundle scenario in `tests/test_remote.py`.

- One node on Saga (D271, FR-SSH-24): `prepare_saga_node_parent` (`freeze`, D302) in `mcp_tools.py` calls
  `prepare_saga_node` in `api/hpc_jobs.py`, which reads node X's charge and multiplicity,
  opens or continues a node request (`saga/requests/<id>.json` in the investigation
  folder, D320a) and stores the preview as pilot `saga_node`. The keeper's `_saga_node` reads the
  operator's `.submit-node.json` with `saga_access.node_policy`, checks the preview again
  (`check_node_preview`: echoed request, every step's charge and multiplicity, the frozen
  coordinates, D302) and signs `submit_node`. In `remote/saga_prepare.py`, the operator command
  `enroll-jobs` (`enroll_jobs`) pins the project minimum and TS job descriptions, and
  `node_operation` runs the pinned generator on the agent's XYZ (`prepare_node`), checks it
  (`check_node_input`, a stdlib port of `job_pilot._verify_input`), freezes the coordinates
  (D302: `freeze` is 1 to 4 bonds, angles or dihedrals; `frozen_coordinates` reads a record,
  `freeze_shape` checks the list against `FREEZE_LIMIT`, `freeze_plan` writes one `B`, `A` or
  `D ... F` line per coordinate and `freeze_coordinates` adds them with `ModRedundant`; the
  helper's `freeze_distance` stays the D266 pilot's one pair) and counts starts
  per request (`node-request-<id>.json`, D271c). D288: `_parent_fits_role` refuses a node with
  no role and a transition state without a frozen coordinate (D302e). D289: without `request_id`,
  `_request_with_room` continues the node's request with room (`request_note`; a new one if
  Saga counts it full). D292, D302f: `_frozen_values` reads each frozen coordinate from the input's
  first step (the `frozen` answer: atoms, elements, type, value, unit, and on a bond a note
  when bonded by `atom_matching`'s rule or far apart, over 3.5 Å). A record with
  `freeze_distance` still reads as one frozen bond. D290:
  the keeper's `_bare_xyz` writes a bare XYZ name in `geometries`; `_prepare_saga`'s refusals
  name `prepare_saga_node_parent`. Tests: `tests/test_saga_node_helper.py`,
  `tests/test_saga_node_transport.py` and the node scenarios in `tests/test_remote.py`.
- Exceptions to the Saga node-job order (D303, FR-SSH-42, part 1): in `remote/saga_prepare.py`
  the operator command `enroll-scratch` (`enroll_scratch`) stores the wrapper's scratch root in
  `.scratch-root.json` (`read_scratch` loads it, `checked_scratch` validates a path,
  `scratch_root` returns it for the helper). `work_space` reads the run folder from the wrapper
  log's `Work space:` line, `own_attempt` checks that the log belongs to the attempt's job and
  `run_output` returns the `.out` under the root (regular file, no links). `node_progress` reads
  at most 1 MiB of it and needs no signature. `snapshot_node_output` (signed) copies it to a new
  `salvage/<stem>-<n>.out` with a JSON record (64 MiB, 5 per attempt; purposes `scan_top`,
  `salvage` and `time_limit`, the last for a wall-time stop, A220); `read_snapshot` loads a
  snapshot and `converged_part` cuts it at the last converged point; `prepare_node_scan_top`
  then works from the snapshot, and `exception_shape` checks the `exception` record that goes
  into the receipt. `saga_access.node_progress` and `check_snapshot` check the operations
  (keeper PROTOCOL 16). In `api/hpc_jobs.py` the confirmation action `saga_exception` (`own` is
  None, so nothing approves it automatically) is served by `saga_exception` at `POST
  /api/hpc-jobs/{server_id}/attempts/{attempt}/exception`; `describe_exception` and
  `_exception_text` write what the dialog and the review show, `_snapshot` takes the snapshot
  and `_prepare_top` prepares the scan top from it. `prepare_saga_scan_top` in `mcp_tools.py`
  takes `while_running` and `reason`. `read_saga_node_progress` (route `GET
  .../attempts/{attempt}/progress`, MCP tool of the same name) runs `tail_progress` and
  `output_progress` on the output; `saga_watch._progress` adds a line from the last MiB to the
  watcher's note. Tests: `tests/test_saga_exceptions.py` and the running-scan scenario in
  `tests/test_remote.py`.

- Stop and salvage of Saga node jobs (D303d stop, e, FR-SSH-43, part 2), in `remote/saga_prepare.py`:
  `salvage_node` (its own signed op, not `cancel_node`) takes `salvage_snapshot`, runs `scancel`
  (30 s), waits with `settled_size` for the output to stop growing and takes a second snapshot
  if it grew; `same_snapshot` compares a request with the stored one. `saga_access` has
  `check_salvage` (the signed stop and its result) and `check_snapshot_read` (which snapshots a
  scan top or continuation may read). In `api/hpc_jobs`: `exception_choices` (the two ways for a
  running scan), `_salvage`, `salvage_follow_up`, `salvage_text` and `salvage_record` (the
  write-once `salvage` part of the attempt's file in `saga/`). `Action.choices` and `Confirmation.choices`
  (`api/live`) carry the choices to `ClaudeRequestDialog.tsx`, which preselects nothing and keeps
  Confirm disabled until a pick; `saga_watch.mark_salvaged` tells a salvaged job from the
  person's Stop. The keeper's protocol is 17. Tests: `tests/test_saga_salvage.py`, the salvage
  scenarios in `tests/test_remote.py`, `tests/test_saga_exceptions.py`, `tests/test_saga_watch.py`,
  `tests/test_claude_panel.py` and the e2e test in `frontend/e2e/claude.spec.ts`.
- TS from a chosen structure (D303b, FR-SSH-44, part 3): in `remote/saga_prepare.py`,
  `prepare_node_ts_structure` prepares all steps of the TS job description from an XYZ in
  `geometries/` used only if its SHA-256 is the approved one; `structure_fields` checks the
  request's fields, `SOURCE_LIMIT` is the 200 characters of `source`, and the `opens` argument of
  `check_request_open` lets this kind open a request while counting as a TS child. In
  `remote/saga_access.py`, `NODE_STRUCTURE_FIELDS` and `check_structure_preview` (the keeper's
  check, protocol 18). In `api/hpc_jobs`: `saga_ts_from_structure` (the route, reached only
  through the confirmation), `_structure_summary` (the dialog text), `_prepare_structure`,
  `_named_bonds` (the named bonds with lengths), `_structure_bytes` (the XYZ as Claude wrote it)
  and `_named_text`. In `api/live`, `Action.route`, `path_for` and `params_for` pick the route by
  exception kind. Tests: `tests/test_saga_ts_structure.py`, the structure scenario in
  `tests/test_remote.py` and the guide test in `tests/test_claude_panel.py`.
- Standing rules for one exception (D306, FR-SSH-47, A223): the page's part is `components/StandingRules.tsx` (Standing rules, a `details` under the head of the Saga tab in `ServerPanel.tsx`, shown for server `saga`, logged in or not: form, list with uses, End rule; `e2e/saga-rules.spec.ts`, T-UI-123); `standing_rules.py` keeps each
  investigation's rules in `standing-rules/<uuid>.json` in the config folder with its folder
  (`create`, `end`, `rules`, `claim` under one lock, `held`, `release`, `record_use`, `notice`,
  `forget`, which `playgrounds._unlink` calls on detach) and reads the clear top itself
  (`converged_part`, `scan_points` with the app's Gaussian parser, `clear_top`). Routes in
  `api/standing_rules.py`: `GET /api/saga-rules` (the MCP tool `list_saga_standing_rules`),
  `POST /api/saga-rules/create` and `POST /api/saga-rules/{id}/end` (page only, `_person_only`;
  NOT_OFFERED). `api/live.py` `_standing_rule` takes a use in `ask` for a `scan_top_running`
  request and runs it without the dialog (`Confirmation.standing_rule`), giving the use back
  when it did not end done; `api/hpc_jobs.py` `saga_exception` sends it to `_top_on_rule`
  (`_read_running`, the snapshot, the digest check, `_prepare_top` with `expect_top` and the
  `stop` hook, `NOT_CLEAR`); `wire_exception` and `_approved_by` name the rule for the helper
  and the review. `mcp_server.Bridge._ask` words the answer; `api/claude.py` `rule_notice` and
  `ClaudePanel.tsx` show the panel's line; `api.ts` `sagaRules`, `createSagaRule`,
  `endSagaRule`. Tests: `tests/test_saga_standing_rules.py`.
- The input builder of Saga node jobs (D279, FR-SSH-34), in `remote/saga_prepare.py`: the
  operator command `enroll-builder` (`enroll_builder`, printed by `builder_text`) pins a script
  in `.submit-node.json` (`builder`, `generator_sha256`) after `trusted_executable`, the
  wrapper's trust checks, and `try_builder`, the test on each enrolled job description
  (`check_built`, on `WATER` or `--test`, `trial_geometry`), which `enroll_jobs` also runs.
  `enrolled_builder` checks it again before every preparation (the default `BUILDER` keeps the
  pre-D279 checks); `generate` and `run_builder` write the XYZ (`xyz_text`, the stem as the
  comment), run it with `builder_env`'s `CHEMBOOK_*` variables (`builder_output`, 90 s,
  `builder.log`) and read the input. `commit_node` records the builder's name; `node_preview`
  shows it, `saga_access` checks it (`_builder_named`) and `hpc_jobs._builder_text` adds it to
  the review. The standard builder is `remote/saga_build_input.sh`. Tests:
  `tests/test_saga_builder.py`.
- The layout rule of node inputs (D279d, FR-SSH-35), in `remote/saga_prepare.py`: `layout`
  (`step_kind`, `check_layout`, `needs_frequency`) classifies each linked step; `check_node_input`
  applies it, `constrain_optimization` edits the one optimization step (`optimization_step`,
  `keyword_match`, `step_spans`), `output_step_count` counts the job steps an output prints
  (`Opt Freq` as two). `child_input` returns the TS child from the optimization step on, or None,
  and `prepare_node_child` then builds the whole TS input on the parent checkpoint's geometry
  (`checkpoint_name` None, nothing staged). `saga_access` checks previews with the same
  `layout`; `preopt_modes.preoptimization_modes(rule=True)` and `checkpoint_ts.node_parent_geometry`
  read parents of any layout. `init` (`install_helper`, `NODE_ONLY`, `node_enrollment`) enrolls a
  pilot without the D266 reference (D279a). Tests: `tests/test_saga_builder_layout.py`.
- The Saga work folder (D281, FR-SSH-36), in `remote/saga_prepare.py`: `check_root` takes any
  `WORKSPACE_NAME` beside `jobdescriptions`; `fresh_root` gives `init` only an empty folder;
  `switch` (`init NEW_FOLDER --switch`) refuses while `jobs_in_flight` finds a queued or running
  node job, moves `WORKSPACE_FILES` and `.submit-node.json` to `retired-<attempt>` and keeps the
  builder. `saga_access.WORKSPACE` is the same pattern for the keeper's enrollment check and the
  app's preview checks in `api/hpc_jobs.py`. Tests: `tests/test_saga_workspace.py`.
  Shared by every Saga node job in `api/hpc_jobs.py`: `_node_status`, `_node_answer` and
  `_node_call` ask the helper about a recorded attempt, `_prepare_call` has a job prepared from
  another one, `_node_request` and `_prepare_in_request` prepare one in the node's request (and
  once more in a new one when Saga counts it full), `_attempt_files` copies an attempt's files
  home, and `_NODE_KEPT` lists what a job keeps of the record it was prepared from.
- The TS child of a Saga node parent (D271b, FR-SSH-25) reuses `inspect_preoptimization_modes`
  and `prepare_ts_from_preoptimization`: for a `saga_node` parent, `_saga_parent_evidence` in
  `api/hpc_jobs.py` copies the parent's log, output and `.fchk.gz` with `_attempt_files` (the
  keeper's scoped `download`, keeping the remote modification times) and runs `preopt_modes.inspect_node_parent`
  (D302c: `node_parent_modes` gives each imaginary mode the D269 evidence of every frozen
  bond; a mode is eligible on at least one; with no frozen bond `coordinate_change` decides
  for a frozen angle or dihedral, A202; a record with `freeze_distance` is one frozen bond);
  `checkpoint_ts.frozen_section` reads the frozen lines back from the input;
  `_prepare_saga_child` checks the mode and checkpoint (`checkpoint_ts.checkpoint_bytes`), sends
  `prepare_node_child` and checks the result with `checkpoint_ts.verify_ts_input`. In the helper,
  `prepare_node_child` and `child_input` keep steps 4 and 5 of the TS job description's input,
  and `node_operation` re-reads the parent's checkpoint (`parent_results`) when submitting.
  `saga_access.check_child_preview` is the keeper's check.
- Seed and results of a Saga node (D271e, D271f, FR-SSH-26): `SeedIn` on `PrepareNodeIn` and
  `_seed` in `api/hpc_jobs.py` check and store the seed, which `_seed_text` puts in both
  reviews. `import_saga_node_result` (`/attempts/{attempt}/import`) copies the attempt's log and
  output (`_saga_finished_output`, checked with `preopt_modes.completed_copyback`), stages the
  output with `imports.Staging` and commits it onto the request's node as an ordinary import,
  writing `_provenance` into the new calculations' notes; a second import is
  refused while `_imported` finds the attempt's own provenance line in a calculation's notes
  (D320a: read from the database; the app's check is the file's `verification`). `_whole_file` refuses
  an import whose optimization, TS optimization or frequency step would not be written (a
  "preview" step) and lists the other steps left out as `steps_left_out`, with the plan's
  `warnings` (D304, FR-SSH-40). D305: a constrained parent is imported with `ImportOptions.constrained_beside`, so `_StepsPlanner` keeps its
  constrained optimization and frequency job on the node beside its geometry (`held_step`,
  `Plan.held_beside`; `imports._at_held` and `commit` store the frequency job as at it);
  `_parent_end_rows` passes that calculation as `ImportOptions.continues_scan` for its TS
  child, which `imports.continued_scan` continues as for a scan. These options are set by
  `_node_options`. FR-SSH-54: `src/chembook3d/saga_starts.py` holds what an import must prove.
  `copied_whole` (`NotCopiedYet` when not; `saga_watch.copy_changes` then follows the job on for
  `COPY_LOOKS` looks). `retry_start`, called by `_retry_link` with the stopped attempt's output,
  gives `ImportOptions.retried`: `imports._start_rows` takes the retry as started where that job
  did, also in the stored `start_geometry`. `earlier_job` (D336, a second parent or TS
  child) gives `ImportOptions.replaces_earlier`, or the reason that ends the refusal:
  `_slipped` keeps an earlier parent whose bonds are right from one whose bonds changed (D345;
  `stays_refused` keeps the watcher from trying that one again),
  `_not_known_wrong` reads the earlier TS child's verdict, `_not_replaced` what rests on the
  geometry (an IRC too; `_guesses`: never the request's constrained parents and scans). The planner's
  `_not_in_place_of` checks molecule, level and, for a TS child, that it continues what the node
  holds (warning NOT-REPLACED, which `_refusal` repeats); `Plan.replaces_earlier` and the warnings
  SECOND-PARENT and SECOND-CHILD say it, `_say_replaced` puts it in the verdict (`replaced`), and
  the node's history gets `saga_geometry_replaced`; `replaced_by` refuses a single point from the
  replaced job. `import_undo._single_points_on` passes over a frequency job at a constrained
  parent's end (`levels.at_held_beside`). Tests: T-SSH-75 in `tests/test_saga_cycle.py`, `tests/test_saga_retry.py` and
  `tests/test_node_geometries.py`, T-SSH-79 in the first; T-SSH-59 in
  `tests/test_remote.py` and `tests/test_node_geometries.py` (`preopt_fixture`'s `start`/`end`
  move the geometry).

- Following the agent's Saga jobs (D272g, FR-SSH-27): `saga_watch.py`. `hpc_jobs._action` calls
  `saga_watch.follow` for each node attempt the helper reports submitted, which writes the `watch`
  part of `saga/<attempt>.json` in the investigation folder; the computer's own last look is in
  the config folder's `remote/saga-local.json`. `saga_watch.run`, started in
  `app._lifespan`, calls `check` every minute; it looks at each due attempt (every `EVERY`, 30
  minutes) while Work on its own is on and the keeper holds the server's login: `check_one`
  sends `node_status`, lists and reads the wrapper log (`parsers/saga_job.py`) and imports a
  completed output with `hpc_jobs.import_node_result`, the body of `import_saga_node_result`,
  which ends the followed job itself (`mark_imported`, D322d). `update` writes only its changes
  into the file's current watch part, and `_looked` lets a result imported meanwhile stand;
  `_failed` keeps an unexpected error on its own entry; `gives_up` (start or submission, wall time,
  `STALE`) is also `saga_carry.unfinished`'s limit (D322b); `_renew` remembers only
  `saga_lease.Elsewhere` (D322e). D337, FR-SSH-55: `_by_slurm` asks Slurm (`hpc_jobs._node_status`
  with `slurm`) when the log does not say how the job ended; `slurm` in the watch part keeps what
  Slurm said and a digest of the log until the next look. `saga_job.last_start` finds the start
  that counts in a log with two.
  Its keeper calls run with `client.QUIET`, which marks them `watch` so `Keeper.quietly` leaves
  the idle time as it was (keeper `PROTOCOL` 9). D312d: `api/live.ChangeTracker` sets `client.QUIET` for every request with the agent header too, so nothing the agent asks counts as use; in the keeper, `quietly` sets its own `_QUIET` for that request and every `session.used` goes through `_use`, which skips quiet requests (the person's use meanwhile still counts). `keep_going.wait_for_jobs` reads
  `saga_watch.jobs`; A222: what Claude is told is short: `saga_watch.ended_text` is one line per
  ended job (what changed and the next tool; the rules are in the guide), `keep_going.
  finished_reason` joins those lines with one pointer to the guide's "You are working on your
  own", `GOAL_CHECK` and `waiting_reason` are one sentence each, and `list_local_jobs` and
  `list_saga_node_attempts` take `compact` (an MCP default, `api/local.py` `list_jobs`,
  `hpc_jobs.list_saga_node_attempts`); the cap of `mcp_server.MAX_ANSWER` is unchanged.
  `saga_watch.jobs`, which gives a job's state alone as `status` and a running job's line from
  its output (D303c) beside it as `progress` (`keep_going.Job.detail`), so a running job with a
  progress line still counts as under way; `api/claude.py` `stop_check` answers "wait" while
  only Saga jobs run, and
  `keep_going.hook_main` asks again; `saga_watch.summary` is `saga` in `/api/claude/autonomy`,
  shown by `sagaWatchText` (`util.ts`) in `ClaudePanel.tsx`. A key typed in the panel's
  terminal (`_typed`, counted in `live.panel_typed`) ends a wait (`live.saga_waits`). D287: the
  UserPromptSubmit hook (`claude_panel.stop_hook`, `keep_going.prompt_main`, `chembook3d
  claude-prompt`) posts `/api/claude/prompt-seen`, which stores `live.prompt_typed`; a stop check
  ends the turn at once when the person typed since. Tests:
  `tests/test_saga_watch.py` and `test_saga_watcher_follows_the_agents_node_jobs` in
  `tests/test_remote.py`.
- Verifying a Saga node TS or minimum and its single point (D272d–f, FR-SSH-28):
  `remote/saga_verify.py` `verify` (class `_OutputCheck`) judges an output's bytes (steps from `parsers/gaussian.py`,
  the mode from `preopt_modes._frequency_evidence`, the displaced geometry from `_displaced`;
  D302d: `frozen` lists the held coordinates and the verdict reports every frozen bond, at
  least one meeting the D269 floor; each bond's `rule` is `D269` or, for a further bond with a direction, `direction` with
  `DIRECTION_SHARE`, D273). A single point (FR-SSH-46, A221) is judged by `_verify_sp`: normal
  termination, `ParsedStep.scf_failed`, the node's geometry (`_node_basis` in `api/hpc_jobs.py`
  reads it and the tolerance), charge and multiplicity, a negative energy; spin contamination
  only warns. It is stored and shown like the others.
  `import_node_result` in `api/hpc_jobs.py` runs it as it imports (a TS child's ChkBasis steps
  take the parent's basis set, `_parent_basis`, A199) and writes the verdict
  (`_shown` drops the frequency geometry) to the notes and the import marker (`_write_marker`);
  `_verdict_follow_up` says what is left (for a TS child that is not verified,
  `_ts_follow_up` with `_starts_left`, D338). D342, FR-SSH-57: `_verdict_on` runs the check for
  both the import and a check again, and `saga_slip.say_bonds` adds the bonds a minimum changed
  since its work started (`work_start`: the job's input, a retry's or displaced rerun's first job;
  `structure_compare.changed_bonds`, the rule of `compare`) as `changed_bonds` and in the reason;
  `saga_slip.follow_up` is then the next step. A notice: `verified` is not touched. Tests:
  T-SSH-78. `verify_saga_node_result`
  (`/attempts/{attempt}/verify`, `VerifyIn`) checks again; `BondIn` on `PrepareTSIn` stores a
  child's named bonds. A bond outside the molecule is refused by `_check_further_bonds` (preparing)
  and `_refuse_unknown_atoms` (checking again, from the verdict's `unknown_atoms`; D333b).
  `prepare_saga_node_sp` (`/attempts/{attempt}/prepare-sp`) copies the
  files with `_attempt_files`, checks the verdict, digest and checkpoint
  (`checkpoint_ts.validate_checkpoint`) and sends `prepare_node_sp`; the record is kind `sp`,
  reviewed by `_node_summary`. In the helper, `enroll_jobs` takes an optional third (SP) job
  description, `prepare_node_sp` writes the checkpoint's geometry (`checkpoint_xyz`,
  `fchk_sections`) and checks the generated input (`check_sp_input`, which says whether the
  first step reads `Geom=Check`; then `checkpoint_name` is set and `submit_node` stages the
  verified checkpoint, D274); `START_LIMITS` holds the
  per-request starts. `saga_access.check_sp_preview` is the keeper's check. Tests:
  `tests/test_saga_verify.py` (T-SSH-64), the SP tests in `tests/test_saga_node_helper.py` and
  `test_saga_node_ts_is_verified_then_its_single_point_prepared` in `tests/test_remote.py`.
- What ended a Saga node job and its one retry (D272c, FR-SSH-29): in the helper,
  `classify_failure` (`log_ending`, `output_steps`, `optimization_step`) and `node_failure`
  (operation `node_failure`), `ending_by_slurm` with `SLURM_ENDED` (D337: the class by Slurm's state
  first, used by the watcher too; `node_status` gives that state when asked with `slurm`, keeper
  PROTOCOL 23), `prepare_node_retry` (`last_point`, `same_geometry`,
  `checkpoint_atoms`); retries are kept in the request's `retries` and left out of `started`,
  and a TS child retry stages the retried child's own checkpoint at submission.
  `saga_access.node_job` checks the failure report and `check_retry_preview` the retry. In
  `api/hpc_jobs.py`, `get_saga_node_failure` (`/attempts/{attempt}/failure`, `_node_failure`)
  and `retry_saga_node_job` (`/attempts/{attempt}/retry`); `_retry_text` starts the review and
  the notes. `saga_watch.check_one` stores the class as `failure`, which `ended_text` tells
  Claude. Tests: `tests/test_saga_retry.py` and
  `test_saga_node_job_that_did_not_converge_is_retried_once` in `tests/test_remote.py`.
- A wall-time stop with no output copied back (A220, FR-SSH-45): inside `node_failure`,
  `time_limit_copy` takes the run directory's `.out` once with `snapshot_node_output` (purpose
  `TIME_LIMIT`, unsigned, no exception) and `time_limit_found` finds it again; the class is then
  `wall_time` with `copy`, and `time_limit_top` gives a scan's `top`, which stops the retry.
  `own_checkpoint` names a TS child whose retry needs its own checkpoint; `prepare_node_retry`
  reads the copy's last point; `ended_snapshot` lets `prepare_node_scan_top` read the copy.
  `saga_access._time_limit_ok` checks `copy` and `top` (keeper PROTOCOL 19); in
  `api/hpc_jobs`, `_failure_follow_up`, `_time_limit_copy` (the scan top's `snapshot`) and
  `_exception_text`; `saga_watch.ended_text` names the copy. Tests: the A220 tests in
  `tests/test_saga_salvage.py` and `tests/test_saga_retry.py`.
- A relaxed scan of a Saga node request (D277, FR-SSH-31): `prepare_saga_node_scan` in
  `mcp_tools.py` calls `prepare_saga_node_scan` (`/prepare-scan`, `PrepareScanIn`, `ScanIn`) in
  `api/hpc_jobs.py`, which shares `_prepare_node_job` with the parent route; the record is kind
  `scan` and `_scan_text` writes the review and the notes. In the helper, `prepare_node_scan`
  (`scan_fields`, `scan_plan` with `SCAN_LIMITS`, `coordinate_value`) checks the input as for a
  parent and `scan_input` writes the lines with `constrain_optimization` (which
  `freeze_distance` also uses) and drops step 5; `START_LIMITS['scan']` counts the scans.
  `saga_access.check_scan_preview` (`scan_lines`, `constraint_lines`) is the keeper's check.
  `saga_watch.KINDS` names it. Tests: `tests/test_saga_scan.py`,
  `test_saga_relaxed_scan_is_prepared_reviewed_and_imported` in `tests/test_remote.py`;
  `gaussian_text.relaxed_scan` writes a synthetic scan output.
  The TS child from the scan's top (D277b): `prepare_saga_scan_top` in `mcp_tools.py` calls
  `prepare_saga_scan_top` (`/attempts/{scan_attempt}/prepare-top`, `ScanTopIn`, `DropIn`) in
  `api/hpc_jobs.py`; `_curve_text` writes the curve. In the helper, `prepare_node_scan_top`
  reads the output with `read_scan` (`scan_points`, `scan_steps` with `aligned_rmsd`,
  `scan_shape`, `SHAPES`) and checks the input with `check_node_input(ts=True)`;
  `saga_access.check_top_preview` recomputes the shape. On import, `_scan_start_rows` passes
  `ImportOptions.continues_scan` and `imports.continued_scan` makes the TS optimization
  continue the scan, and `ImportOptions.scan_beside` keeps a Saga scan on its node beside
  the node's geometry (A203). `saga_verify._coordinate_change` checks an angle or dihedral.
  Tests: `tests/test_saga_scan_top.py` and the same end-to-end test.
  A scan that continues or reverses another (D277b): `prepare_saga_scan_next` in
  `mcp_tools.py` calls `prepare_saga_scan_next` (`/attempts/{scan_attempt}/prepare-next`,
  `ScanNextIn`; `_scan_output_digest` is shared with the top) in `api/hpc_jobs.py`, and
  `_scan_text` names the scan it follows. In the helper, `prepare_node_scan_next`
  (`next_fields`, `DIRECTIONS`, `scan_start_xyz`, `scan_job_input`); a scan's D272c retry is
  `retry_scan` in `prepare_node_retry` (`RETRYABLE['scan']`). `saga_access.check_next_preview`
  (`_shape_again`, shared with `check_top_preview`) and the scan branch of
  `check_retry_preview` are the keeper's checks. Tests: `tests/test_saga_scan_next.py` and
  `test_saga_scan_is_reversed_and_its_stopped_reversal_retried` in `tests/test_remote.py`.
- The operator's node job settings (D278, FR-SSH-33): in the helper, `set_resources` (CLI
  `set-resources`) writes the private `.node-resources.json` (`RESOURCES_FILE`, read by
  `read_resources`; `RESOURCE_BOUNDS`, `resources_within`), `commit_node` pins the kind's values
  in each preparation record (`kind_resources`; `record_resources` reads 1/40/24 for older ones,
  `as_asked` leaves them out of the lost-reply comparisons), `node_operation` refuses a submit
  with other values and passes them to `stage_and_submit`, and the budget charges
  `allocation(values)` per ledger line (`line_resources`). `node_budget` also returns `resources`
  per kind. The keeper's `saga_access.resources_within` replaces the 1/40/24 equality for node
  jobs (`prepare_node`, `node_job`), and `api/hpc_jobs.py` sends the record's values with
  `submit_node`; `resources_text` and `_budget_text` describe them for the agent and
  `sagaResourcesText` (`frontend/src/util.ts`) for the panel. The D266 pilot keeps `RESOURCES`.
  Tests: `tests/test_saga_resources.py` and the job settings scenario in `tests/test_remote.py`.
- The standing budget and unattended Saga submissions (D272a–b, FR-SSH-30): in the helper,
  `set_budget` (`set-budget` command), `read_budget`, `charge_budget` (in `node_operation`'s
  submit lock; `fits_after_a_job_ends` decides whether the refusal says to wait, D338),
  `budget_state` and `line_charge` (`job_times`: `slurm` for sacct and squeue,
  then `wrapper_log`; `REQUEUED_AFTER`, and `known_end` and `settle` for the saved ends, D345), and operations `node_budget` and `cancel_node` (`stopped_by_person`
  makes `node_failure` say cancelled). `saga_access.node_budget`/`check_budget` and the
  signed `cancel_node` in `node_job`; keeper op `saga_node_budget` (protocol 10).
  `autonomy.Autonomy.saga_jobs` is set by `PUT /api/claude/autonomy` (`saga_jobs`) only. In
  `api/live.py`, `submit_prepared_job`'s `own` is `_own_saga_submission`, which asks
  `hpc_jobs.unattended_submission`; `_action` passes `unattended` to `saga_watch.follow`.
  `get_saga_budget` (`/budget`, `saga_budget`, kept by `saga_watch.keep_budget`) and the
  page-only `/attempts/{attempt}/stop` (`stop_saga_node_job`, `saga_watch.mark_stopped`);
  `saga_watch.summary` lists `unattended` and `budget`. D322a: `hpc_jobs._stop_confirmed` reads
  what the helper's scancel said; `_cancel` refuses (409) and marks nothing when it is no stop,
  and `_salvage` then records `stop_unconfirmed`, which `_say_unconfirmed` puts in the answer.
  D312e Pause/Resume/Stop all: helper `PAUSE_FILE` (`.node-pause.json` in the control folder), `refuse_paused` inside `.submit-node.lock` in `node_operation`, `minimum_operation` and `ts_operation`, `set_pause` (operator `pause`/`resume`, signed `pause_node_jobs`/`resume_node_jobs`), `paused` in `node_budget`; `saga_access.node_pause`, keeper op `saga_node_pause` (protocol 20); routes `GET`/`POST /{server}/pause`, `POST /resume`, `POST /stop-all` in `api/hpc_jobs.py` (`_persons_own`, `_unfinished` from `saga_watch.unfinished`, `_stop_record`, `_cancel`; not MCP tools; the GET is quiet, D312d); UI `components/SagaJobs.tsx` in `ServerPanel.tsx` (band, confirmation listing the jobs).
  D320c-d, the Saga lease and recovery: helper `LEASE_OPERATIONS` (`take_lease` signed with `force`, `renew_lease`, `release_lease` signed, `lease_status`, `node_attempts`) in `lease_operation`; `lease_by` checks the `by` every op in `NODE_OPERATIONS - ACCOUNT_OPERATIONS` carries (popped before the op's own fields and signature), `check_lease` (take a free lease, renew its own, refuse another's with `held_text`) runs inside `.submit-node.lock` before every such op and again in the submission's lock; `lease-<investigation>.json` in the control folder (`read_lease`, `valid_lease`, `LEASE_LAPSE`, `lease_clock`); `claim_and_submit(ids=...)` writes the investigation and node into the claim and receipt (`RECEIPT_IDS`; `saved_outcome` strips them; `receipt_ids`, `node_attempts`). Keeper: `lease` on `saga_prepare_node`/`saga_node_job`, op `saga_node_lease` (PROTOCOL 22); `saga_access.check_by`, `node_lease`, and `by` on `_request`, `prepare_node`, `node_job`, `node_progress`. App: `saga_lease.py` (`computer` = `remote/computer.json`; `acting` builds the `by` of every node keeper call in `api/hpc_jobs.py` and `saga_watch.check_one`, refused after Hand over; `renew`; `shown`; `recover` and `_rebuilt`, `"recovered": "Saga"`); `saga_records.mark`/`marked` (`handed_over` in `saga-local.json`); `saga_watch._renew` once per look and server (`_refused`, `_elsewhere`, `lease_changed`, `summary`'s `elsewhere`); `hpc_jobs._leases` and `_leased_here` (what Stop all lists and stops); routes `GET /{server}/lease`, `POST /{server}/lease/take`, `POST /{server}/lease/hand-over` in `api/saga_lease.py` (page-only, NOT_OFFERED). UI `SagaLease` in `components/SagaJobs.tsx` (`api.ts` `sagaLease`, `takeSagaLease`, `handOverSagaLease`; `sagaWatchText` shows `elsewhere`). Tests: the lease tests in `tests/test_saga_node_helper.py` and `tests/test_saga_node_transport.py`, `test_one_computer_follows_and_the_other_takes_over_and_recovers` in `tests/test_saga_watch.py`.
  Panel: `AutonomyDialog`'s Saga tick
  box and the `claude-unattended` list in `ClaudePanel.tsx`, `sagaBudgetText` in `util.ts`.
  Tests: `tests/test_saga_budget.py`,
  `test_saga_node_jobs_go_unattended_within_the_budget_and_the_person_stops_them` in
  `tests/test_remote.py` and `frontend/e2e/claude-autonomy.spec.ts`.

- The local preparation pilot (D266, FR-SSH-19) connects `api/hpc_jobs.py` and
  `api/live.py` to the keeper's fixed SSH subsystem. `remote/job_pilot.py` validates
  files, applies an optional one-distance freeze to the linked optimization step,
  guards the one-time submission in SQLite and records the receipt. D342: a refusing keeper reply
  says whether the connection or the reply was `lost` (`Keeper._answer`, `saga_access._lost`,
  `client.KeeperError.lost`); only then does `hpc_jobs._call` speak of reconnecting.
  `remote/preopt_modes.py` inspects the attributed pre-optimization result.
  `remote/checkpoint_ts.py` compares the formatted checkpoint geometry and electronic
  state with the parent result and validates the receiving TS input. See the scientific
  cases in `tests/test_preopt_modes.py` and staging checks in `tests/test_hpc_jobs.py`.
  `tests/fake_ssh_server.py` provisions the fixture and `tests/hpc_pilot_runner.py`
  implements the synthetic wrappers. See 05 §9 for an interactive local run.

- Agent job follow-up (D266, FR-SSH-18): `check_server_job` in `mcp_tools.py` calls
  `api/server_files.py` with the Slurm ID and an optional submission folder or wrapper log.
  `parsers/saga_job.py` interprets the UiBKvant wrapper evidence. The route uses the keeper's
  existing scoped reads and the same Gaussian inspection as the file summary. Tests in
  `tests/test_saga_job.py` and `tests/test_remote.py` exercise the parser and MCP-to-SSH path.

### Keeper and login

- `remote/servers.py` keeps the saved servers in `remote/servers.json` in the config folder (Saga first, nothing secret).
- `remote/keeper.py` is the keeper, `python -m chembook3d.remote.keeper --config <folder>`: a process of its own on 127.0.0.1 that holds each server's asyncssh connection and one shell.
  - `SHELL_COMMAND`: bash with the login files and a `PROMPT_COMMAND` printing OSC 1337 `CurrentDir`, read back by `Shell._track`.
  - The last `OUTPUT_KEEP` (1,000,000) characters of output are kept for `attach`.
  - It answers one JSON line per request after checking the token in `remote/keeper.json` (mode 600).
  - It logs in by the server's own keyboard-interactive or password prompts (`Login.ask`: one answer per prompt; a repeated prompt ends the login as refused; no keys or agent).
  - It checks host keys against `~/.ssh/known_hosts` and `remote/known_hosts`, logs out after the idle time and ends when nothing is left.
  - The idle time (D278e, FR-SSH-32) is the app's `idle_hours` setting (`settings.idle_hours`, 1–72 h, default 24), read from `settings.json` in the config folder at each check (`Keeper.idle_limit`) so a change reaches live logins; `--idle` (seconds) fixes it for tests. Settings, Servers sets it through `PUT /api/settings`, which no MCP tool offers.
- `remote/client.py` is the app's side (`ensure` starts it detached, outside uv's job object on Windows when allowed; `call`, `attach`).
- Routes `/api/remote/...` in `api/remote.py` (the Claude panel's local checks plus a required Origin; quiet in `live.QUIET`; not MCP tools).
- Frontend: `components/SidePanel.tsx` holds the side panel's tabs (Claude, each logged-in server, and the HPC tab with its Cluster list and "Add a cluster…", D127; `hpc.ts` has the header button's `hpcLabel` and Sigma2's `CLUSTER_PRESETS`). `components/ServerPanel.tsx` holds a server's login steps and terminal, and `terminal.ts` the xterm.js setup both tabs share.

### Import from here and Send to <server> (D122e, D122f)

- Import: the keeper's `list` and `download` ops over SFTP. `/files`, `/import` and `/batch-import` copy into a temporary folder and stage through `imports.Staging.add(..., device=)` or `batch_import.scan(..., origin=, shown=, device=)`, so the origin is `<server>:/path` and `last_device` is left alone.
- `components/RemoteFilesDialog.tsx` picks the files and hands them to `ImportDialog`/`BatchImportDialog` through their `remote` prop.
- Remote downloads use `remote/keeper.py`'s `_download_destination`: POSIX basenames must be valid ordinary Windows filenames too, and the resolved destination must remain in the chosen local folder. Original remote paths and safe companion names stay intact. `tests/test_remote_download_paths.py` covers traversal, devices, alternate streams and ORCA trajectory names.
- Send: the keeper's `upload` op (exclusive create unless `replace`), route `/send`, buttons in `components/XyzEditor.tsx`.

### X11 windows (D123a, A70)

- `Server.x11` and `x11_display` (`servers.forwarding`), passed to the keeper's `login` and `shell` ops as `x11` (`Session.x11`; `shell` with `restart` replaces a running shell).
- `open_shell` asks asyncssh for `x11_forwarding="ignore_failure"`, and `status` reports each shell's `x11` and `x11_ready` (`keeper.x11_answers`). Keeper `PROTOCOL` 2.
- The tab's X11 row in `ServerPanel.tsx`.
- `FakeSaga` forwards X11 (`x11=False` refuses), its shell's `xclient` opens the display, and `FakeXServer` stands in for Xming.

### The inspect and scans commands (D123c, D129, D138)

- `inspect FILE` is defined in `keeper.RC` and prints OSC 1337 `Inspect=<full path>`. `Shell._track` returns every `REPORT_MARK` report in order, and `feed` gathers the files one command names. `_send_inspect` sends them as one `{"type": "inspect", "paths": [...]}` when the prompt's `CurrentDir` comes back, or after `INSPECT_WAIT` (D129, keeper `PROTOCOL` 6; live only, not replayed). `status` reports `inspect`; keeper `PROTOCOL` 3. `FakeSaga`'s shell has `inspect` too.
- D138: `keeper.RC` defines `scans FILE` (OSC 1337 `Scans=`, `keeper.ASKED`; `Shell._send_inspect` sends each kind as its own message, `{"type": "scans", "paths": [...]}`). `ServerPanel`'s `onScans` → `SidePanel`'s `onScanEditor` → App's `openScanEditor`.
- `RemoteFilesDialog` has `onScanEditor` ("Scan editor (n)") and `onAdd` (the editor's "Add from <server>…").
- `POST /{id}/refresh` reads the files again (`scan_editor.refreshed` keeps `Scan.order`, `carry` moves the pieces), and `POST /{id}/save-to-server` calls the keeper's `upload` with `free` (`Keeper._upload_free`). Keeper `PROTOCOL` 7.

### Claude reads server files (D124, A71)

- `api/server_files.py`: routes `/api/server-files/...` open to loopback callers without an Origin (the MCP read tools `list_servers`, `list_server_files`, `read_server_file`, `summarize_server_file`, `get_server_structure`).
- The keeper's `read` op (a byte range, `MAX_READ`) and `within=True` on `list` and `download` resolve every path with the server's realpath and refuse one outside the shell's current directory (`keeper.within`, `Outside`). Keeper `PROTOCOL` 4, checked by `READER_PROTOCOL`.
- `Copies` (in `app.state.server_copies`) keeps whole-file copies for search, deep pages and summaries by size and time, dropped by the `logout` route and at shutdown.

### Claude writes new files (D126, A72)

- The page-only route `PUT /api/remote/servers/{id}/claude-writes` sets the keeper's `writes` (per login, `Session.writes`). `status` reports `writes` and `written`, shown as `claude_writes`/`claude_written` and the "Let Claude add new files on this server" row in `ServerPanel.tsx` (one label for every server, where in its `WRITES_HINT` tooltip, D298).
- `POST /api/server-files/{id}/write` (MCP tool `write_server_file`, `ToolSpec.allowed_in_app`, so in `mcp_tools.PANEL_ALLOWED`) calls the keeper's `write` op (`Keeper._write`: exclusive create, new folders, `WRITE_PART` names, `_free` copy names, a `written` message to the terminal) and, with `based_on`, returns the difference. Keeper `PROTOCOL` 5, checked by `WRITER_PROTOCOL`.
- Tests: `tests/fake_ssh_server.py` (`FakeSaga`: password then code; a tiny shell, or the real bash on Linux); the UI tests run it on port 8767.
- Rehearsal of a whole catalytic cycle (Linux only): `tests/saga_cluster.py` is a small Slurm behind `FakeSaga` on which the real helper submits (job table, `squeue`/`sacct`/`scancel`, wrapper logs, faults; by itself with `python -m tests.saga_cluster`; `UNKNOWN_FORMS` lists what is guessed about the real wrapper), `tests/saga_gaussian.py` writes the outputs from the submitted input and the invented structures of `tests/saga_library.py`. `tests/saga_agent.py` is a scripted agent that follows the panel's guides with the MCP tools alone, `tests/saga_rehearsal.py` the app, the person and the loop of turns. Tests: `tests/test_saga_cluster.py`, `tests/test_saga_cycle.py` (a clean cycle, one with faults, a table of single faults: a fix moves a case from `STOPS` to `RECOVERS`).

## Archive to long-term storage (D315)

- Records (migration 0040): `models.ArchiveLocation` (the folder remembered per server), `ArchiveRun` (token, server, location, script path, last report path, the stored plan, state) and `ArchiveRecord` (an output the archive took: old and new origin, job folder, SHA-256, `differs_from_import`, the apply's history entry; one per SourceFile (unique), deleted by Undo, cascaded with its SourceFile).
- `services/archive.py`: `parse_location` (full path or `host:/path`), `collect` (outputs with no record, by origin: the chosen server, this computer, skipped with a reason), `plan` (`_jobs`, `_fill_server_jobs` with siblings, `%chk` via `_checkpoint` and choices, `_fill_helper_jobs` for `node-<attempt>/` folders, `_fill_local_jobs` (a planned `File` lists every SourceFile it is in `outputs`: the same file imported twice is one file), `_apply_ticks`, `_layout` with `part` names and `_node_folders` from earlier records), `Plan.as_dict`/`stored`, `index_rows`, `script_name`, `spec`; the report: `report_number`, `parse_report`, `check`, `new_origin`, `apply` (one `archive` history entry); `undo_kinds`, `undo_plan`, `undo` (`undo_archive`); `import_origin` (the import-time origin, for `repairs._finish_saga_parent`) and `archived_from` (`SourceFileOut.archived_from` in `api/routes.py`, in the read-only copy only with origins, `snapshot.ORIGIN_FIELDS`).
- `services/archive_script.py`: the pure bash generator (`Spec`, `Entry`, `script`; `REPORT_HEADER`, `COLUMNS`, `STATUSES`, `GOOD`); imports nothing from `chembook3d.remote`.
- `api/archive.py`, routes `/api/archive`: `GET ""` (`list_archive_runs`), `POST /plan` (`plan_archive`, read), `POST /runs` (`write_archive_script`), `POST /runs/{id}/outputs` (`send_archive_outputs`), `GET /runs/{id}/report` (`read_archive_report`), `POST /runs/{id}/apply` (`apply_archive_report`), `GET`/`POST /applies/{entry_id}/undo` (page only, NOT_OFFERED). GETs take the page (no Origin needed) or the agent (`_reader`); POSTs go through `_agent`, which tells the agent (`X-Chembook-Client: claude`) from the page (Origin): the page creates the script with the keeper's `upload` (`free`) and outputs with `place`; the agent only with `write` (D126/D301 go-ahead), else the answer names the Archive window's button. `_listings`/`_tree` list only the outputs' folders (the archive folder itself only for the page's plan); `_read_report` reads the newest report beside the run's script. `ARCHIVE_PROTOCOL` 21. Plan and outputs are quiet in `live.QUIET`. `routes._history_list` adds `archive.undo_kinds`.
- Levels of theory (D316, A232, FR-ARC-08): `archive.level_outputs` (per composite level of `Energies.options`, the SourceFiles behind its energies: `energy_calculation_id`, `thermo_calculation_id` of E/H/G/G_qh, and `_geometry_optimization`) and `archive.narrow` (called by `api/archive._plan` after `collect`, before the folders are listed: keeps the jobs of `_jobs` holding a taken output, sets `Collected.levels`, `level_options`, `outside_levels`). `PlanIn.levels` (also `plan_archive`/`write_archive_script`), the answer's `levels` (`{key, label, jobs}`), `chosen_levels`, `counts.outside_levels`; the run's stored plan keeps `levels`, `ArchiveRun` out has `levels` (labels). Window: the Levels of theory fieldset at the top of `PlanView` (`tickLevel` in `ArchiveWindow`, which resets the file ticks). Test: `tests/test_archive.py` (T-ARC-05).
- Discard (D317, FR-ARC-09, T-ARC-06): `archive.discard` (refuses while an `ArchiveRecord` of the run stands; `run.state` stays `applied` after an undo, so the records decide; sets `state = "discarded"`, a string column, no migration) and `archive.refuse_discarded`; `api/archive.py` `discard_archive_run` (`POST /runs/{id}/discard`, via `_agent`, MCP `discard_archive_run`) and `_run`, which answers 409 "run N was discarded" for report, apply and outputs. Window: `DiscardRunDialog` (shown in place of the window, as `DeleteScriptDialog`), Discard… in the run list on a run with `applied_outputs === 0`, discarded runs greyed.
- Keeper (PROTOCOL 21): `ASKED["ArchiveReport"]` (message `archive_report`), `link` on listed links in `_list`, op `place` (`Keeper._place`, `MAX_PLACED`, `PLACE_DEPTH`).
- Frontend (PR 2): `components/ArchiveWindow.tsx` is the Archive window (`ArchiveWindow`: cluster and folder fields, Plan with the tree of job folders and ticks that re-plan through `include`/`exclude`, Write script, `RunView` with the command, Send outputs from this computer, Check report and Apply report, the list of runs) and `UndoArchiveDialog` (preview, then confirm; 409 blockers, as `UndoMergeDialog`). `src/archive.ts` holds the pure helpers (`setTick`, `tickLists`, `serverPath`, `runOfReport`; `tests/archive.test.mjs`). It opens from the investigation menu (the `archiving` window, not in a playground or read-only copy) and from `Archive…` on a logged-in server's tab (`ServerPanel` → `SidePanel` `onArchive`). The keeper message `archive_report` reaches `ServerPanel` → `SidePanel` `onArchiveReport` → the `archiveOffer` window, a banner in `App.tsx` whose button opens the window on that run's report (`runOfReport` finds the run by the script's name). `CalculationList.SourceFileBox` shows `Was: <device> <path>` from `SourceFile.archived_from` (with the differs note); `HistoryList` describes `archive`/`undo_archive` entries and its Undo button covers `undo: 'archive'`. `api.ts`: `archiveState`, `archivePlan`, `archiveWrite`, `archiveSend`, `archiveReport`, `archiveApply`, `archiveUndoPreview`, `undoArchive`.
- Delete script (PR 3, D315d, A229-1, A231): `services/archive_delete.py` (pure; imports nothing from `chembook3d.remote` or `chembook3d.api`): `collect` (the standing records' jobs, each file with its sum from `models.ArchiveFile`, migration 0041, written by `archive.apply` from `Checked.files` and removed by `archive.undo`; outputs only for an older apply; the `<stem>-pc/` files of a `host:path` run) and `script` (`HEAD`, `BODY`: check-only by default; `--delete` needs a terminal and the word `delete` from `/dev/tty`; `check_hosts` (one `ssh` per host), `copy_problem`, `original_problem`, then `rm -- "$f"`; a new `<stem>.log.txt`). `api/archive_delete.py`, routes `/api/archive/delete-script`: `POST ""` (the page's download, NOT_OFFERED) and `POST /save` (`make_archive_delete_script`: a new file in the investigation's `archive/` folder, `sync.IGNORED`); neither imports `chembook3d.remote`. Frontend: Make delete script… on an applied run in `ArchiveWindow`'s run list opens `DeleteScriptDialog` (shown in place of the window), `api.archiveDeleteScript`.
- Tests: `tests/test_archive.py` (T-ARC-01, T-ARC-02: the script run with bash and rsync, skipped on Windows or without rsync; another host through an `ssh` stub; T-ARC-04: the delete script run with bash, its confirmation typed in a pseudo-terminal, its routes with the keeper refusing, its text and its module's imports), the archive scenario and the `ArchiveReport` lines in `tests/test_remote.py` (T-ARC-03); the window in `frontend/e2e/saga.spec.ts` ("import outputs from the directory", plan, ticks, Write script).

## Claude in the notebook (D91, A38)

- `mcp_server.py` is `chembook3d mcp` (stdio, the official `mcp` SDK's low-level server). It turns tool calls into requests to the running app at 127.0.0.1 with the header `X-Chembook-Client: claude`.
- `mcp_tools.py` lists the tools (read, write, confirm) and builds their input schemas from the app's own OpenAPI description, so a new route needs a tool or an entry in `tests/test_mcp.py`'s NOT_OFFERED.
- `mcp_server._refused_arguments` refuses arguments the schema does not list, nested ones too (`mcp_tools.unknown_keys`), before anything is sent (D329a). An argument Claude should be able to give must therefore be in `input_schema`.
- The full list of MCP tools is `mcp_tools.TOOLS`, and of confirm actions `mcp_tools.CONFIRM_DESCRIPTIONS` (run by `api/live.py`'s `ACTIONS`).
- Steps of calculations for Claude (D224): `get_calculation_steps` and `trim_scan` call the page's routes in `api/pathway.py` with `geometry=false`; `GET /api/calculations/{id}/steps/{frame}` (`pathway.step_structure`) gives one structure as XYZ; `GET /api/local/jobs/{id}/steps` and `/steps/{frame}` in `api/local.py` read a job through `api/inspect.job_inspection`, as the Inspect window does (D220). A frame number is the one integer path parameter the MCP bridge passes (`mcp_server.Bridge.call`).
- Claude's imports (D225): `import_folder` and the `*_folder_import` tools call the page's `/api/batch-imports` routes; `POST /api/server-files/{id}/import` in `api/server_files.py` gathers files through the checked copies (`Copies`, `_gathered`) and stages them as `api/remote.py` does for the page; `api/local_files.py` reads a local output as Inspect does (`summarize_file`, `get_file_structure`, sharing `server_files._step_summary` and `structure_text`); `list_folder` is `GET /api/folders`, the one read tool with `ToolSpec.asked`, which keeps it out of `PANEL_ALLOWED`.
- Claude reads PDFs (D232): `read_pdf` is `GET /api/local-files/pdf` in `api/local_files.py`, over `services/pdfs.py` (pypdfium2, one `_LOCK` since PDFium is not thread-safe; limits of one answer at its top, A162). Pictures come back in the answer's `images` (base64 PNG with `page`), which `mcp_server._answer` turns into MCP image content after a line naming each; any route can hand Claude pictures this way. `summarize_file` refuses a PDF with a pointer to `read_pdf`. Tests: `tests/test_read_pdf.py`, with PDFs written by `tests/pdf_text.py`.
- Claude draws a structure (D233): `draw_structure` is `POST /api/builder/picture` (`PictureIn`, a `StartIn` with `smiles`, `numbers`, `legend`) over `services/pictures.py`: RDKit's Cairo drawer, the 2D layout `redraw.layout` and, for a structure, `redraw.flat` (what `to_drawing` hands Ketcher, with `atomNote` numbers). The PNG goes back in `images` as for `read_pdf`. Tests: `tests/test_draw_structure.py`.
- Crystal structures (D234): `services/crystals.py` reads a CIF with gemmi (`read_cif`: the cell filled by symmetry, molecules grown to the nearest copy of each bonded site, copies grouped by their labels, disorder part 1 kept) and talks to the COD (`search`, `fetch_cif`, through `_client`, which tests replace). `api/crystals.py`: `find_crystal_structures` (`GET /api/crystals/search`) and `get_crystal_structure` (`POST /api/crystals/read`, each molecule a build in `app.state.builds`). `services/inspection._crystal` makes each molecule a step ("crystal_molecule") for Inspect and `summarize_file`. Tests: `tests/test_crystals.py`, with CIFs written by `tests/cif_text.py`.
- Claude asks the open page (D226): `api/page.py` queues a `PageCommand` in `LiveState.commands` and waits for the report; `GET /api/live` hands pending commands to the tabs (`LiveState.listeners` says whether any tab is open). In the page, `frontend/src/pageCommands.ts` (`usePageCommands`) claims a command and reports back, and `runPageCommand` in `App.tsx`, with one function per command, does it with the page's own code: `ask('canvas', 'tidy-all:…' | 'image:…')` and `ask('drawer', 'figure:…')` for what lives in `Canvas.tsx` and `EnergyDrawer.tsx` (answered through `onTidy`, `onImage`, `onFigure`), state setters for the rest. A new page tool is a route in `api/page.py`, a case in `runPageCommand` and a `ToolSpec`; view-only ones set `allowed_in_app`.
- Claude's exports (D226): `exports.py` writes a new file in the investigation's `exports` folder (never over one; `.png`, `.svg`, `.html`); the page hands an image over with `POST /api/page/commands/{id}/file`, and `POST /api/snapshot/save` writes the read-only copy. `sync.IGNORED` leaves the folder out. `send_scan_path` is `POST /api/scan-paths/local` (D318b), as `start_local_scan_path`.
- Claude's profile tools (D227): the drawer's routes in `api/energy_profiles.py` check a pathway Claude gives (`_checked`: known ids, `pathways.resolve`, the branch) and keep a profile's lost pathways; `live.PROFILES` and `LiveState.profiles_version` count Claude's writes, `frontend/src/live.ts` (`useLive`'s `onProfiles`) hears it and `App.tsx` starts the drawer anew (`drawerKey`). `delete_energy_profile` is a confirm action with no `own` rule in `live.ACTIONS`. `PUT /api/thermochemistry` (`api/energies.py`) is `set_thermochemistry`; `sterics.difference_summary` is what `get_steric_difference` reads. Tests: `tests/test_profile_tools.py`, `frontend/e2e/profile-tools.spec.ts`.
- An id that no longer opens (D291): `history.gone` says when it was deleted or which node it was merged into, added to `records.get`'s `RecordNotFound` and `routes._get_node`'s 404. Tests: `test_a_gone_node_says_why` in `tests/test_agent_lookups.py`.
- Claude's lookups and answer size (D282): `api/lookup.py` over `services/lookup.py` gives `find_nodes` (`GET /api/lookup/nodes?name=`, names compared after `lookup.folded`: case, accents and signs dropped, Greek letters spelled out) and `get_neighbours` (`GET /api/lookup/neighbours/{id}`, through a member's group too). `mcp_server._fitted` cuts every answer to `MAX_ANSWER` characters (longest texts, then the longest lists and objects by half at most, each ending in a note and never picked again once down to one entry, then the text's end, with a note first; D296), in a worker thread so other calls go on, since the Claude panel cannot read the file Claude Code would keep a longer one in; `_shortened_inputs` gives the `/api/hpc-jobs/` tools' `input` as `short_input` (start and route lines). `list_saga_node_attempts` is `GET /api/hpc-jobs/{server}/node-attempts` (`hpc_jobs._node_attempts`: records in `prepared-jobs/`, the watcher's `saga-watch/` entries, the `saga-node-imports/` markers). Tests: `tests/test_agent_lookups.py`.
- What Claude is told: `mcp_server.INSTRUCTIONS` (every client) and `claude_panel.NOTEBOOK_GUIDE` (the panel's CLAUDE.md). Keep both in step with the tools: D222 brought them up to the local jobs of D213; `mcp_tools.IMPORT_HELP` describes the import options.
- `api/live.py` holds the app side:
  - `ChangeTracker` counts every successful change by client and sets `history.SOURCE` to "claude" for Claude's requests.
  - `GET /api/live` is the long poll open tabs wait on (`frontend/src/live.ts` reloads on a change made elsewhere).
  - `PUT/GET /api/selection` is what the tab shows.
  - `/api/confirmations` holds Claude's delete requests (`ACTIONS`), which the app runs in-process only after the page's Confirm (`components/ClaudeRequestDialog.tsx`; the answer needs a loopback `Origin`); `_run` ends a request that raises as failed with `crashed`, never left running, D322h).

## Claude panel (D92, A39)

- `claude_panel.py` writes the per-investigation working folder in the config folder:
  - `chembook3d-mcp.json` with only the chembook3d MCP server of D91 when the app has it;
  - `chembook3d-settings.json` pre-approving `mcp_tools.PANEL_ALLOWED` (its tools of kind "read", and `write_server_file`, whose go-ahead is a switch in the app, D126) and `WebSearch` (D230; `WebFetch` is left to ask per site, and while Claude works on its own is pre-approved only for the hosts of `LITERATURE_SITES`, D275), and denying shell and editing tools;
  - a CLAUDE.md with the notebook's rules;
  - `.claude/commands/`, Claude Code's project slash commands, from `assets/commands/` (`write_commands`; `/build-mechanism`, D263g, marked `disable-model-invocation` so only the person starts it, D294);
  - `.claude/skills/`, the help skills of D294 from `assets/skills/<name>/SKILL.md` (`write_skills`, which removes a skill named in `.chembook3d-skills.json` that the app no longer ships). `scripts/make_skills.py` writes them from sections of `README.md` and `docs/user-guide.md` (its `SKILLS` table names the sections); run it after changing one, since `tests/test_skills.py` compares them. The settings add `SKILL_SETTINGS` (no inline shell in skills, no bundled skills).
- It runs only `claude` in a pseudo-terminal (`pty` on Linux, pywinpty on Windows), with `--tools` and `PANEL_TOOLS` (WebSearch, WebFetch, ToolSearch, and Skill for the help skills, D294) as its only built-in tools (`command`, D276), `--no-chrome` (D285), `--setting-sources project,local` (one value; a separate word would be sent as the first message) so the person's own settings never load (only their `model`, `_users_model`, is copied into the panel settings, D312a) and `--append-system-prompt-file CLAUDE.md` (Claude Code skips a CLAUDE.md that the Read deny covers); `DENIED_TOOLS` denies shell, file and agent tools and `mcp__claude-in-chrome` in the settings too. `environment` raises `MAX_MCP_OUTPUT_TOKENS` (D282) and `MCP_TOOL_TIMEOUT` (D285).
  - On Linux the terminal is made the controlling terminal by a few lines of Python run as the program (`_TAKE_TERMINAL`, which then `execv`s it), never by a `preexec_fn`: Python run between fork and exec can deadlock in the threaded server, and JAX warns on every such fork (`tests/test_claude_panel.py`).
- `api/claude.py` hands out one-time tokens and serves the terminal WebSocket, refusing anything not local (bind address, client, Host, Origin); an `Origin` must be the app's own (`api/live.own_origin`: loopback name and the port the request reached, D312c), which every page-only check shares (`jobs._local_page_only`, `remote._check`, `page._page_only`, `live.answer`, `lifetime.shut_down`). `npm run dev`'s proxy passes its own page's origin on as the backend's (`frontend/vite.config.ts`).
- D312b: `settings.inside_config` (resolved path) makes the local file tools refuse the config folder (`local_files._read`, `routes.list_folders`, `routes.import_from_path`, `batch_import.scan`, which also skips it in a recursive scan); `read_pdf` is not covered.
- `components/ClaudePanel.tsx` is the xterm.js panel, the Claude tab of the side panel (`SidePanel.tsx`) docked right in `.app-body`, kept mounted while hidden.
- Tests use `tests/fake_claude.py` through `CHEMBOOK3D_CLAUDE`.
- "Work on its own" (D223, A153): `autonomy.py` holds the switch for the open investigation in memory (`LiveState.autonomy`), the copy of the database it makes when turned on, and the ledger of what Claude made, filled by `services.history.record` through `history.MADE` (set by `api.live.ChangeTracker`).
  - `GET/PUT /api/claude/autonomy` in `api/claude.py`: the page only; a PUT stops every Claude terminal, since permissions are written at the start of a session.
  - `claude_panel.prepare(..., alone)` then allows `allowed_alone(cloud)` and adds `AUTONOMY_GUIDE` to the CLAUDE.md.
  - `api/live.py`: each `Action` has `own`, which says whether Claude made all that the action would remove; `ask` then runs it at once (`unasked`).
  - `api/local.py` passes the job limit to `local_jobs.create_job` for Claude's requests; a job's `started_by` in `job.json` makes its imported result Claude's.
  - D285: `GET /api/claude/wait` (`api/claude.py` `wait_for_jobs`, MCP `wait_for_jobs`, at any time) waits up to `WAIT_MINUTES` with `keep_going.wait_for_jobs` over `_job_lists`, which the stop check shares.
  - D231: while it is on, `claude_panel.stop_hook` adds a Stop hook to the settings: `chembook3d claude-stop` (`keep_going.hook_main`) asks `POST /api/claude/stop-check` (`api/claude.py`), which waits in `keep_going.wait_for_jobs` while a job Claude started runs (local `started_by`, cloud `started_by` written by `cloud_jobs.start_job` from `api/jobs.started_by`) and otherwise asks the goal check once per stretch of work (`LiveState.claude_requests`, counted by `ChangeTracker`, and `stop_checks` per conversation). Claude Code ends a turn after 9 blocked stops in a row, so the settings' `env` and `claude_panel.environment` set `CLAUDE_CODE_STOP_HOOK_BLOCK_CAP` (`STOP_HOOK_CAP`, 1000).
  - The panel's tick box, warning (`AutonomyDialog`, shown on the page through a portal) and bar are in `components/ClaudePanel.tsx`; `util.limitText` mirrors `autonomy.limit_text`.

## Claude's structure tools (D144, A89)

- `POST /api/builder/run` (MCP read tool `build_structure`) runs the window's tools as `StepIn` steps through the same `_apply` as `/edit`, on atoms from 1 (`_from_one`), from a node (`_start` opens its own read-only session), XYZ text or nothing.
- `POST /api/builder/check` (`check_structure`) and every run's answer carry `_report`: formula, `electrons_note`, measurements, each metal's bonded atoms (elements not in `minimize.TYPED`) and `_contacts`.
- Saving stays `set_coordinates`; the server's `INSTRUCTIONS` and `claude_panel.NOTEBOOK_GUIDE` say to use them.
- D148: each run is kept by its `build_id` (`api/builds.py`, `app.state.builds`, the last `MAX_BUILDS` in memory), which `StartIn`, `GeometryIn` and `NodeIn` take instead of XYZ. `builder.open_sites` picks a metal's open site; `add_molecule` binds `donors` (`DONORS`) at `distance` (`_bound`); `add_hydrogens` takes `count`; `/run`'s `_warnings` lists unasked bonds and contacts per step. `list_nodes` takes `include_xyz` (off for Claude through `ToolSpec.defaults`).
- D149: room is distance over van der Waals radii (`builder._vdw`). `_site_fit` tries every open direction (`_site_directions`, `_fits`) and refuses below `TOO_TIGHT`; `_placed` keeps a new atom off its partner's bonds. Minimize holds a placed metal bond (`minimize._placed_bond`) with loose angles, straight angles by `_angle_held`, changed atoms first. `api/builder._trusted` drops implausible drawn bonds so `_close` reports clashes. `mcp_tools._not_null` writes optional fields as their type. `list_nodes` takes `brief` (on for Claude); `mcp_server._json_text` compacts long answers.
- D150: `builder.rotate_fragment` and `align_vectors` turn the atoms given rigidly about an axis of two points (an atom or atoms whose middle counts; default the set's binding axis, `_rigid_axis`), whatever the bonds, naming the bonds to the rest before and after (`_kept_bonds`). Steps `rotate_fragment` and `align_vectors` with `axis`, `vector` and `reference` (`api/builder._points`), Claude's only.
- Flip (D166) and measurements (D151, `measure_nodes`): see "Edit structure window".

## Git sync (D71)

- `sync.py` runs the installed `git`: link, pull on open, push on close or Sync, keep one copy on a conflict, clone. The app stores no credentials.
- Routes in `api/routes.py`. `components/SyncDialogs.tsx` holds the dialogs.
- Ownership during pull, push, link and resolve: see "Notebook identity and ownership".
- Saga records in the folder (FR-SYNC-11, D320a): `saga_records.py` owns `saga/<attempt>.json` (parts `prepared`, `watch`, `salvage`, `verification`; `submission` for one with no Slurm receipt and `place` in its request, D338: `keep_submission` and `submission_next` from `hpc_jobs._action`, `submitting` while the helper's `claimed_outcome` says `UNDER_WAY`, D345; `saga_lease._rebuilt`, the helper's `wrapper_said`; `prepared_order` sorts the list and the note; top-level `saga` host and user, `investigation_id`, `prepared_at`, `updated`, `carried_from`) and `saga/requests/<id>.json`, written atomically under one process lock; `server_for` matches a file's host and user to this computer's server entry; the config folder's `remote/saga-local.json` keeps this computer's last looks and the folders it knows (for Stop all). `hpc_jobs._store_record`, `_record`, `_node_attempts`, `_request_with_room`, `salvage_record`, `_imported` (read from the notes' provenance line) and `saga_watch.follow`/`entries`/`update` use them; `saga_carry.migrate` (from `finish`, at open) moves the older config-folder stores; `sync._add_back_saga` (from `_resolve`) gives the kept copy the other copy's files (`saga_records.union`, `further`: later watch state, then later `updated`); `saga_watch._to_import_again` re-imports an ended job the kept database lacks. `unknowns` names what a recovered attempt cannot know (D322c). `playgrounds.LEFT_OUT` has `saga`. Tests: T-SYNC-09 in `tests/test_saga_watch.py` and `tests/test_sync.py`.
- Handover note per node (FR-SSH-53, D320b): `saga_handover.py` owns `handover/<node>.md` (node IDs are 32 hex characters, validated): `## Facts (written by Chembook)` (`write_facts`: attempts, computers, last and next look, the node's `local-jobs/`, rewritten only when more than its time changed) and `## Agent's notes` (`write_agent`, four fields of at most `FIELD_MAX` characters; marker lines in the text are defused); `LOCK` is `saga_records.LOCK` itself (two locks were taken in both orders), files replaced whole. The choke point is `saga_records` (`change`, `put`, `remove`, `union` call `_notify`, which calls `saga_handover.attempt_changed`, never raising); `refresh` runs at Take over and Hand over (`api/saga_lease.py`); `merge_notes`/`merge_agent` (from `sync._add_back_saga`, D322f) bring back the other copy's agent notes at a sync conflict. Routes in `api/node_handover.py`: `GET` and `PUT /api/nodes/{node_id}/handover`, MCP tools `read_node_handover` and `write_node_handover` (no history entry: the file is the record). Guide: the Saga paragraph of `NOTEBOOK_GUIDE` and the autonomy list in `claude_panel.py`. UI: `components/NodeHandover.tsx` ("Saga work" in `NodeInspector.tsx`, read only, collapsed when over 800 characters, `api.nodeHandover`). Tests: `tests/test_saga_watch.py`, `tests/test_mcp.py`.
- Push after Saga changes (FR-SYNC-12, D320e, A234): `saga_push.py`. `schedule` (called by `saga_handover`) sets one due time `DELAY` ahead (not within `GAP` of the last push); `tick` pushes the open, linked, non-playground investigation with `sync.push` in a thread when due and forgets other folders; `_went_wrong` sets a failed push's retry (`RETRY_FIRST` to `RETRY_MAX`, D322g); `run` polls every `POLL` s and is started and cancelled in `app._lifespan`. Test: `tests/test_saga_watch.py` (`now` is passed in, no waiting).
- Size warning (FR-SYNC-10, D247): `sync.large_files` and `sync.size_warning` (from `NEAR_LARGE`, 80 MB), carried as `SyncStatus.size_warning` / `SyncOut.size_warning`; the frontend says it through `syncMessage` in `SyncDialogs.tsx` and rings the chip's dot (`.sync-chip.size-warning`).
- `tests/test_sync.py` uses a local bare repository as the remote.

## Read-only copy to share (D79, A30)

- `api/snapshot.py` (`POST /api/snapshot`) computes everything the reader can choose (energies per level and type, profiles and tables per reference on the exported pathways) with the API's own functions, drops local paths, copied files and history, and writes it as gzip+base64 JSON into the viewer page `frontend/dist-snapshot/snapshot.html`.
- That page is a second Vite build (`vite.snapshot.config.ts`, entry `snapshot.html` → `src/snapshot/`) with every script and style inlined, so it opens from disk.
- It reuses the canvas (`readOnly`), `ProfileChart`, `Viewer3D` and `OverviewSections`, with its own read-only parts: `snapshot/SnapshotApp.tsx` (the page), `snapshot/Panels.tsx` (the side panel, as text with nothing that edits) and `snapshot/Drawer.tsx` (`SnapshotDrawer`, with `EnergyTableView`).
- Helpers both builds share are in `src/util.ts`. Both drawers take a pathway's colour and legend name from `profileStyle.ts` (`pathwayLabels`, `pathwayLegend`).
- It opens on the view the app showed (D128, A73): the export sends `view` (D105's view state plus the node `mode`), `snapshot._view` cleans it with `view_state.clean`/`current` (none sent: `view_state.load`), and the copy carries it with a random `copy_id`. `snapshot/data.ts` `openingView` starts from it, then from the reader's own choices kept in localStorage per `copy_id` (`rememberView`).

## Starting and stopping (D107, A54)

- `cli.py` is `chembook3d`: `chembook3d mcp` starts the MCP server (D91), `chembook3d shortcut` makes the shortcut, `--no-browser` opens no tab, and `--launched` (set by the launcher) stops the server when the last tab closes.
- Ctrl+C in the terminal: uvicorn stops cleanly, then raises SIGINT again; `cli.main` catches the KeyboardInterrupt, so it ends with status 0 and no traceback. The lifespan in `app.py` closes and pushes the open investigation and prints one line from `shutdown_sync_line` (what happens next when it was not pushed).
- `launcher.py` is what the shortcut runs, by its path with the base Python (`python -I`, standard library only, so a pull may replace it):
  - already running → only a tab;
  - its own page on port 8764 shows the steps;
  - `git pull --ff-only` on a clean `main` only;
  - rebuild when `git rev-parse HEAD:frontend` differs from `frontend/dist/.chembook3d-build` (written by `scripts/build_frontend.py`; a failed rebuild puts the old build back);
  - then `uv run chembook3d --launched` with no window, waiting for it;
  - everything in `launcher.log` in the config folder.
- `shortcut.py` is `chembook3d shortcut` (Windows .lnk through the Shell's link object in-process via ctypes, Linux .desktop, WSL a .lnk to a hidden VBScript running `wsl.exe`, written by powershell.exe) and saves uv's path and the tools' folders in `launcher.json`.
- `api/lifetime.py`: tabs long-poll `GET /api/presence` and send a goodbye beacon on `pagehide`.
  - Every request with a known tab's `X-Chembook-Client` counts as a word from it. A tab with a request still running is never dropped as silent (`TabRequests` middleware, `Lifetime.asking`/`answered`), since its long poll may wait behind it for one of the browser's six connections.
  - A `--launched` server stops `GRACE` s after the last goodbye or `SILENCE` s without a tab.
  - `POST /api/shutdown` (loopback Origin only, not an MCP tool) closes and pushes, then sets uvicorn's `should_exit`.
- Frontend: `lifecycle.ts` keeps the presence, and `components/ShutDown.tsx` holds the button, the launcher's notices and the page a stopped tab shows.

## Scripts

- `scripts/make_demo.py`: builds a small demo investigation (used by the UI tests too). `--mismatch` gives branch A's transition state other atoms than its neighbours, for the tests of the checks on atoms.
- `scripts/make_showcase_demo.py` builds the showcase demo (D170) from published ioChem-BD CML files, downloaded into a cache and checked against `scripts/showcase_manifest.json`. It drives the app's own HTTP API through a TestClient, so it shows what a user's clicks would do (tests in `tests/test_showcase_demo.py`).
- `scripts/build_frontend.py` runs `npm ci` and `npm run build` the same way on Windows, Linux and WSL, and refuses a Windows Node.js found through the PATH under WSL.
- `scripts/check_wheel.py`: the release build's check that a wheel carries `chembook3d/static/` and `chembook3d/static-snapshot/snapshot.html`.
- `scripts/coverage_combine.py`: joins a coverage run's data files, counting the local worker's copies in job folders as `local_worker.py` (docs/architecture.md, Tests).
- `frontend/scripts/bundle-budget.mjs`: the last step of `npm run build`; the size budgets of the main chunk and `snapshot.html`.

## Backend tests

- `tests/`: pytest. `tests/portability.py` is the cross-OS zip check CI runs (T-OPS-01).
- `tests/fixtures/` holds public sample outputs: `gaussian/` from GoodVibes and cclib, `orca/`, `xtb/`, `crest/`, `iochem/` (ioChem-BD CML) and `sterics/` (SambVca reference set). Sources and licences are in `tests/fixtures/README.md`.
- `tests/test_parser_sweeps.py` reads every fixture with CRLF line ends and cut off at many points, calling the parsers directly so a crash is not hidden by the Inspect window's retry.
- `tests/gaussian_text.py` writes small synthetic outputs for cases the samples lack, including the custom-basis `--Link1--` chains (`python -m tests.gaussian_text <folder>` writes them for the UI tests).
- Notebook identity and ownership tests: see that section.
- `tests/stress.py` builds the stress investigation (500 nodes, 1,000 edges; `python -m tests.stress <folder>`); `tests/test_stress.py` times the routes the canvas loads, and `conftest.pytest_terminal_summary` prints the times.

## UI tests

- `frontend/e2e/`: Playwright UI tests against the real backend, one spec per feature (for example `e2e/refetch.spec.ts`, `e2e/local-jobs.spec.ts`, `frontend/e2e/equilibrium.spec.ts`).
  - `playwright.config.ts` starts the backend (:8766) and the fake SSH server (:8767) and runs one test at a time (`workers: 1`: the backend has one open investigation). Everything goes to a fresh temporary folder (`E2E_DIR`), app settings included.
  - `e2e/global-setup.ts` builds the demo once into `E2E_DIR/demo-template` (`scripts/make_demo.py`), once more with `--mismatch` into `E2E_DIR/demo-mismatch-template` (`openDemo(page, DEMO_MISMATCH_TEMPLATE)`), and writes the synthetic Gaussian files.
  - `e2e/helpers.ts` holds what the specs share. `openDemo` opens the test's own copy of the demo (`demoFolder`: copied from the template on first use, without the lock and owner files, under `E2E_DIR/demo-copies/`), so a test may change the demo freely and needs no clean-up; the same test opening it again gets the same copy. Also `browseTo` and `openFolder` (the folder dialog, waiting for the listing), `newInvestigation`, `startPage`, `investigationCommand`, `canvasNode`, `pressInView` and `bringIntoView` (fit the canvas before clicking, see #188), `dragBy`, `deferred`, `pageSettled` and `canvasSettled` (waits while the canvas is `aria-busy`, which `Canvas.tsx` sets from a canvas switch until its delayed fit ends and while it centres a card, then for the pan and zoom to hold still).
  - No fixed waits: hold an answer back with `deferred` and a route, wait for the response (`page.waitForResponse`, then `response.finished()`) or the request that follows it, and use `pageSettled` before asserting that something did not happen. App settings are shared by all tests: a test that changes one puts it back in a `finally`.
  - CI runs the UI tests in two shards per OS (`npm run test:e2e -- --shard=N/2`, which splits by spec file). Keep the halves about equal: `local-jobs.spec.ts` is in two files (`e2e/refine-local.spec.ts` holds the later tests, its name sorting it into shard 2; `e2e/local-jobs-helpers.ts` their shared `WATER`). Each shard runs `global-setup.ts` itself, so a spec must not rely on state an earlier spec left. The jobs "UI tests (ubuntu-latest)" and "UI tests (windows-latest)" in `ci.yml` only gate on all shards, as the repository's ruleset requires those names. On Windows `ci.yml` puts the temporary folder (so `E2E_DIR`, and pytest's in the Backend job) on D:, because flushed writes on the system disk C: stall for minutes at times.
- `frontend/tests/`: Node unit tests (`npm run test:unit`, Node 24+), such as `frontend/tests/api-identity.test.mjs`.
- The identity specs (`energy-request.spec.ts`, `investigation-identity.spec.ts`): see "Notebook identity and ownership".
- `e2e/accessibility.spec.ts`: axe-core (`@axe-core/playwright`) on the start page and an open canvas; no critical or serious violation.
- `e2e/stress.spec.ts`: builds the stress investigation and reports how long its canvas takes to draw.
- `E2E_PORT` and `E2E_SAGA_PORT` (default 8766 and 8767) move the backend and the fake SSH server, for a second run on one computer.
