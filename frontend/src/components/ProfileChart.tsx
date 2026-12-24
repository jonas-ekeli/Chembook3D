import {
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type MouseEvent,
  type PointerEvent,
  type ReactNode,
  type RefObject,
} from 'react'
import { createPortal } from 'react-dom'
import {
  balanceText,
  displayUnit,
  energyTypeName,
  formatDelta,
  type PathShift,
  type ProfilePoint,
  type ProfileStyle,
  type Profiles,
  type Settings,
} from '../api'
import { minus } from '../cardEnergy'
import { closesCycle } from '../util'
import { dashOf, FONTS, pathwayColours, styleOf } from '../profileStyle'
import { textWidth, tickDecimals, ticks, valueRange, wrapText } from '../profileAxis'

/** The figure's own colours, in every saved PNG and SVG whatever the theme (D185). */
const PAPER = {
  zero: '#98a2b3',
  grid: '#eaecf0',
  mark: '#b42318',
  check: '#b54708',
  tagFill: '#fff4e5',
  tagEdge: '#fdb022',
  tagText: '#93370d',
  faint: '#98a2b3',
}
/** D185: on screen in the dark theme the chart takes the theme's colours instead. */
const DARK: typeof PAPER = {
  zero: 'var(--text-faint)',
  grid: 'var(--chart-grid)',
  mark: 'var(--danger)',
  check: 'var(--warn)',
  tagFill: 'var(--no-ts-bg)',
  tagEdge: 'var(--warn-strong)',
  tagText: 'var(--warn-text)',
  faint: 'var(--text-faint)',
}

/** D198: the lines of a wrapped text, each under the one before, in its `<text>`. */
function Lines({ lines, x, row }: { lines: string[]; x: number; row: number }) {
  if (lines.length === 1) return <>{lines[0]}</>
  return (
    <>
      {lines.map((line, k) => (
        <tspan key={k} x={x} dy={k ? row : 0}>
          {line}
        </tspan>
      ))}
    </>
  )
}

/** D181: the drawer's text on screen, larger than the figure's own, since a figure fitted to the
 * drawer is drawn smaller than its size; never in a saved PNG or SVG (`profileFigure.figureOf`). */
export const SCREEN_TEXT = 1.25

/** D181: what pointing at the chart does: hovering a level shows its numbers, a click selects
 * its node or group on the canvas, and the canvas selection is marked. Never in a saved figure. */
export type Pointing = {
  selectedId: string | null
  onSelect: (id: string) => void
  /** D314: a click on level `index` of the `pathway`-th profile shown, as well as the selection. */
  onChoose?: (pathway: number, index: number, point: ProfilePoint) => void
  /** D314: a right-click on a level, at the pointer's place in the window. */
  onMenu?: (pathway: number, index: number, point: ProfilePoint, at: { x: number; y: number }) => void
  /** A branch's name, for the tooltip. */
  branchName: (id: string) => string | undefined
}

export type ChartProps = {
  data: Profiles
  colours: string[]
  names: string[]
  settings: Settings | null
  svgRef?: RefObject<SVGSVGElement | null>
  /** Short tags after a point's name, keyed `profile:point`, such as the TDTS and TDI (D86). */
  marks?: Map<string, string>
  style?: ProfileStyle
  size?: { width: number; height: number }
  /** D181: the text's size on screen as a share of the style's (`SCREEN_TEXT`). */
  textScale?: number
  pointing?: Pointing
  /** D185: drawn on screen in the dark theme (never for a saved figure, which stays light). */
  dark?: boolean
  /** D194: each pathway's steps moved later along the axis, in columns, with the steps after them. */
  shifts?: PathShift[][]
  /** D195: the colour the user chose for each pathway, winning over `colours` and the style's set. */
  chosen?: (string | null | undefined)[]
}

/** Where each point stands along the axis. */
type Columns = {
  /** Whether the pathways are lined up by reaction step. */
  byStep: boolean
  /** The columns along the axis, numbered from 0. */
  columns: number[]
  /** The column of point `index` of the `pathway`-th profile. */
  slotOf: (pathway: number, index: number) => number
}

/** Puts every point of every pathway into a column of the axis. */
function columnsOf(data: Profiles, shifts: PathShift[][] | undefined): Columns {
  // Line the pathways up by reaction step when every one of them moves forward through the
  // steps; otherwise by position along the pathway.
  const byStep = data.profiles.every((profile) =>
    profile.points.every(
      (point, i) =>
        point.step_position !== null &&
        (i === 0 || point.step_position > (profile.points[i - 1].step_position ?? Infinity)),
    ),
  )
  const slots = byStep
    ? [...new Set(data.profiles.flatMap((p) => p.points.map((point) => point.step_position as number)))].sort(
        (a, b) => a - b,
      )
    : Array.from({ length: Math.max(...data.profiles.map((p) => p.points.length)) }, (_, i) => i)
  // D194: a step moved along the axis takes every later step of its pathway with it.
  const moved = data.profiles.map((profile, pathway) => {
    let sum = 0
    return profile.points.map((_, i) => (sum += shifts?.[pathway]?.find((shift) => shift.at === i)?.by ?? 0))
  })
  const slotOf = (pathway: number, index: number) =>
    (byStep ? slots.indexOf(data.profiles[pathway].points[index].step_position as number) : index) +
    (moved[pathway][index] ?? 0)
  // One column per slot, and more where a pathway was moved past the last.
  const count = Math.max(
    slots.length,
    ...data.profiles.flatMap((p, pathway) => p.points.map((_, i) => slotOf(pathway, i) + 1)),
  )
  return { byStep, columns: Array.from({ length: count }, (_, i) => i), slotOf }
}

/** A point's name as drawn, marked when it is a TS or closes a cycle. */
function pointName(data: Profiles, pathway: number, index: number) {
  const points = data.profiles[pathway].points
  const point = points[index]
  const closing = index === points.length - 1 && closesCycle(points.map((p) => p.id))
  return `${point.label}${point.is_ts ? ' ‡' : ''}${closing ? ' ↻' : ''}`
}

/** Says which point is the same node, in the same column and at the same energy, as another. */
function placesOf(data: Profiles, slotOf: Columns['slotOf']) {
  const placeOf = (pathway: number, index: number) => {
    const point = data.profiles[pathway].points[index]
    return `${slotOf(pathway, index)}|${point.id}|${point.relative === null ? '' : point.relative.toFixed(8)}`
  }
  const pathwaysAt = new Map<string, Set<number>>()
  data.profiles.forEach((profile, pathway) =>
    profile.points.forEach((_, i) => {
      const place = placeOf(pathway, i)
      pathwaysAt.set(place, (pathwaysAt.get(place) ?? new Set()).add(pathway))
    }),
  )
  const isShared = (pathway: number, index: number) => (pathwaysAt.get(placeOf(pathway, index))?.size ?? 0) > 1
  return { placeOf, isShared }
}

/** The text sizes, and the distances that go with them. */
function textMetrics(style: ProfileStyle, textScale: number) {
  const fontSize = style.font_size * textScale
  return {
    fontSize,
    scale: fontSize / 11, // every distance that goes with the text scales with it
    nameSize: (fontSize * 10) / 11,
    rowHeight: fontSize + 3,
    family: FONTS[style.font]?.family ?? FONTS.system.family,
  }
}

type TextMetrics = ReturnType<typeof textMetrics>

/** The colours of the text and of the chart's own lines and tags. */
function themeColours(style: ProfileStyle, dark: boolean) {
  const paint = dark ? DARK : PAPER
  if (dark) return { paint, ink: 'var(--text)', soft: 'var(--muted)' }
  if (style.text === 'black') return { paint, ink: '#000000', soft: '#000000' }
  return { paint, ink: '#1c2430', soft: '#667085' }
}

/** The title, what the energies are relative to, and the reference's name. */
function headingOf(data: Profiles) {
  const typeName = energyTypeName(data.type, data.temperature, data.cutoff, data.standard_state, data.job_temperatures)
  const reference = data.profiles.flatMap((p) => p.points).find((p) => p.id === data.reference_id)
  return {
    title: `Δ${typeName} at ${data.level_label}`,
    subtitle: `relative to ${reference?.label ?? '—'}${data.reference_value === null ? ' (no value at this level)' : ''}`,
    referenceLabel: reference?.label ?? '—',
  }
}

type LegendInput = {
  style: ProfileStyle
  names: string[]
  text: TextMetrics
  heading: ReturnType<typeof headingOf>
  left: number
  right: number
}

/** Where the legend goes: how many rows it has and its top left corner. */
function legendPlace({ style, names, text, heading, left, right }: LegendInput) {
  const { fontSize, scale, family } = text
  const rows = style.legend === 'hidden' ? 0 : names.length
  const width = 26 * scale + Math.max(0, ...names.map((n) => textWidth(n, fontSize, family)))
  const x = style.legend === 'top-left' ? left : Math.max(left, style.width - right - width)
  // D108: the legend starts beside the title only where the title ends before it; otherwise,
  // and always at the top left, it goes below the title, so the two never overlap.
  const titleEnd =
    left +
    Math.max(textWidth(heading.title, fontSize + 2, family, 600), textWidth(heading.subtitle, fontSize, family)) +
    12 * scale
  const top = style.title && (style.legend === 'top-left' || titleEnd > x) ? 44 * scale : 12 * scale
  return { rows, x, top }
}

/** One node's name along the bottom, on as many lines as its column needs. */
type BottomName = { id: string; lines: string[]; colour: string }

type NamesInput = {
  data: Profiles
  style: ProfileStyle
  columns: Columns
  /** Wraps a text to the width of a column. */
  wrap: (text: string) => string[]
  colourAt: (pathway: number, index: number) => string
}

/** D109: node names along the bottom, one per node in each column (a node shared by overlaid
 * pathways once), in its pathway's colour where a column holds more than one. */
function bottomNamesOf({ data, style, columns, wrap, colourAt }: NamesInput) {
  const bottomNames = columns.columns.map(() => [] as BottomName[])
  if (style.name_position !== 'bottom') return bottomNames
  data.profiles.forEach((profile, pathway) =>
    profile.points.forEach((point, i) => {
      const here = bottomNames[columns.slotOf(pathway, i)]
      if (!here.some((name) => name.id === point.id))
        here.push({
          id: point.id,
          lines: wrap(pointName(data, pathway, i)),
          colour: colourAt(pathway, i),
        })
    }),
  )
  return bottomNames
}

/** D194: the step names under each column, as wrapped lines; more than one step's where a
 * pathway was moved onto the column. */
function stepLinesOf({ data, style, columns, wrap }: Omit<NamesInput, 'colourAt'>) {
  return columns.columns.map((column) => {
    if (!columns.byStep || !style.step_names) return []
    const here = new Map<number, string>()
    data.profiles.forEach((profile, pathway) =>
      profile.points.forEach((point, i) => {
        const position = point.step_position as number
        if (columns.slotOf(pathway, i) === column && !here.has(position))
          here.set(position, point.step_name || `step ${position}`)
      }),
    )
    if (!here.size) return []
    return wrap(
      [...here.entries()]
        .sort(([a], [b]) => a - b)
        .map(([, name]) => name)
        .join(' / '),
    )
  })
}

type BottomMarginInput = {
  text: TextMetrics
  /** Lines of node names in the fullest column. */
  nameRows: number
  stepNames: boolean
  stepRows: number
  /** The room the step names take under the node names. */
  stepsBelow: number
}

/** The room under the plot for the node names and step names. */
function bottomMargin({ text, nameRows, stepNames, stepRows, stepsBelow }: BottomMarginInput) {
  const { fontSize, scale, rowHeight } = text
  // D110: names along the bottom start just under the plot, with the step names under them.
  if (nameRows) return 16 * scale + fontSize + (nameRows - 1) * rowHeight + stepsBelow
  if (stepNames) return 56 * scale + (stepRows - 1) * rowHeight
  return 28 * scale
}

/** A line of text placed above or below a level. */
type LabelLine = 'value' | 'name'

/** The lines the style puts on one side of each level, nearest first. */
function linesOn(style: ProfileStyle, side: 'above' | 'below') {
  return [style.value_position === side && 'value', style.name_position === side && 'name'].filter(
    Boolean,
  ) as LabelLine[]
}

/** The energy axis: its ticks, how the values are written and the range it covers. */
function valueAxis(data: Profiles, style: ProfileStyle, settings: Settings | null) {
  const { unit, factor } = displayUnit(settings)
  const values = data.profiles.flatMap((p) =>
    p.points.map((point) => point.relative).filter((v): v is number => v !== null),
  )
  const { lo: low, hi: high } = valueRange(values.map((v) => v * factor))
  const yTicks = ticks(low, high)
  const unitDecimals = settings?.energy_decimals[unit] ?? 2
  const decimals = style.decimals === 'unit' ? unitDecimals : Number(style.decimals)
  const tickDigits = Math.max(tickDecimals(yTicks), style.decimals === 'unit' ? Math.max(0, unitDecimals - 1) : 0)
  const valueSettings = settings && {
    ...settings,
    energy_decimals: { ...settings.energy_decimals, [unit]: decimals },
  }
  const valueText = (hartree: number) => {
    const text = formatDelta(hartree, valueSettings)
    if (style.brackets === 'round') return `(${text})`
    if (style.brackets === 'square') return `[${text}]`
    return text
  }
  return { unit, factor, low, high, yTicks, tickDigits, valueText }
}

/** Where a level's labels go; null when an earlier pathway has already labelled the same place. */
type Label = {
  x: number
  above: number // the level the lines above are placed from
  below: number // the level the lines below are placed from
  value: string
  name: string
} | null

/** A level waiting for its label, in one column. */
type ColumnLevel = { key: string; place: string; y: number; value: string; name: string }

type LabelsInput = {
  data: Profiles
  columns: Columns
  placeOf: (pathway: number, index: number) => string
  x: (slot: number) => number
  y: (hartree: number) => number
  valueText: (hartree: number) => string
  rowHeight: number
  linesAbove: number
  linesBelow: number
  /** Levels nearer to each other than this share a cluster. */
  close: number
}

/** The levels of one column, each place once; a repeat of a place gets an empty label. */
function levelsInColumn(slot: number, labels: Map<string, Label>, input: LabelsInput) {
  const { data, columns, placeOf, y, valueText } = input
  const here: ColumnLevel[] = []
  data.profiles.forEach((profile, pathway) =>
    profile.points.forEach((point, i) => {
      if (point.relative === null || columns.slotOf(pathway, i) !== slot) return
      const key = `${pathway}:${i}`
      const place = placeOf(pathway, i)
      if (here.some((level) => level.place === place)) {
        labels.set(key, null) // already labelled for an earlier pathway
        return
      }
      here.push({
        key,
        place,
        y: y(point.relative),
        value: valueText(point.relative),
        name: pointName(data, pathway, i),
      })
    }),
  )
  return here
}

/** Groups levels, sorted from the top, that are too close to be labelled separately. */
function clustersOf(levels: ColumnLevel[], close: number) {
  const clusters: ColumnLevel[][] = []
  for (const level of levels) {
    const last = clusters[clusters.length - 1]
    if (last && level.y - last[last.length - 1].y < close) last.push(level)
    else clusters.push([level])
  }
  return clusters
}

/** Label placement, keyed `pathway:index`. A node shared by overlaid pathways is labelled once.
 * Levels in one column closer than their labels need form a cluster: the labels above stack over
 * its top level and those below under its bottom level, in the order of the levels, so none
 * overlap and each stays on the side the style puts it (D110). */
function placeLabels(input: LabelsInput) {
  const { columns, x, rowHeight, linesAbove, linesBelow, close } = input
  const labels = new Map<string, Label>()
  columns.columns.forEach((slot) => {
    const here = levelsInColumn(slot, labels, input)
    here.sort((a, b) => a.y - b.y)
    for (const cluster of clustersOf(here, close)) {
      const top = cluster[0].y
      const bottom = cluster[cluster.length - 1].y
      cluster.forEach((level, j) =>
        labels.set(level.key, {
          x: x(slot),
          above: top - (cluster.length - 1 - j) * linesAbove * rowHeight,
          below: bottom + j * linesBelow * rowHeight,
          value: level.value,
          name: level.name,
        }),
      )
    }
  })
  return labels
}

type LayoutInput = {
  data: Profiles
  style: ProfileStyle
  settings: Settings | null
  names: string[]
  branchColours: string[]
  chosen: ChartProps['chosen']
  shifts: PathShift[][] | undefined
  textScale: number
  dark: boolean
}

/** Turns the profiles and the style into everything the drawing needs: sizes, colours, texts and
 * positions, in the figure's own units. */
function layoutProfile(input: LayoutInput) {
  const { data, style, settings, names, branchColours, chosen, shifts, textScale, dark } = input
  const text = textMetrics(style, textScale)
  const { fontSize, scale, rowHeight, family } = text
  const theme = themeColours(style, dark)
  // D185: black lines of a black or grey style would vanish on the dark theme's background.
  const colours = pathwayColours(branchColours, style, chosen).map((c) => (dark && c === '#000000' ? 'var(--text)' : c))
  const heading = headingOf(data)
  const left = style.y_axis ? 70 * scale : 24 * scale
  const right = 24 * scale
  const legend = legendPlace({ style, names, text, heading, left, right })

  const columns = columnsOf(data, shifts)
  const { placeOf, isShared } = placesOf(data, columns.slotOf)
  // D111: a node that several overlaid pathways pass through at the same place and energy (a
  // common start, say) belongs to none of them, so its level and labels are drawn in the text
  // colour instead of one pathway's colour.
  const colourAt = (pathway: number, index: number) => (isShared(pathway, index) ? theme.ink : colours[pathway])

  const plotWidth = style.width - left - right
  const slotWidth = plotWidth / Math.max(1, columns.columns.length)
  // D198: a name or step name along the bottom wider than its column wraps onto more lines, so
  // neighbouring columns never overlap.
  const wrap = (label: string) => wrapText(label, Math.max(slotWidth - 4 * scale, fontSize), fontSize, family)
  const bottomNames = bottomNamesOf({ data, style, columns, wrap, colourAt })
  const nameRows = Math.max(0, ...bottomNames.map((here) => here.reduce((sum, name) => sum + name.lines.length, 0)))
  const stepLines = stepLinesOf({ data, style, columns, wrap })
  const stepNames = columns.byStep && style.step_names
  const stepRows = Math.max(1, ...stepLines.map((lines) => lines.length))
  const stepsBelow = stepNames ? stepRows * rowHeight + 4 * scale : 0

  const margin = {
    left,
    right,
    top: Math.max(
      style.title ? 48 * scale : 20 * scale,
      legend.rows ? legend.top + legend.rows * rowHeight + 8 * scale : 0,
    ),
    bottom: bottomMargin({ text, nameRows, stepNames, stepRows, stepsBelow }),
  }
  const plotHeight = style.height - margin.top - margin.bottom
  const halfLevel = Math.min(style.level_width / 2, slotWidth * 0.45)
  const x = (slot: number) => margin.left + slotWidth * (slot + 0.5)

  const above = linesOn(style, 'above')
  const below = linesOn(style, 'below')
  // Room for a second line of labels on the same side, beyond the usual margin; with names
  // along the bottom, every line below the lowest level is kept inside the plot (D110).
  const extraTop = Math.max(0, above.length - 1) * rowHeight
  const extraBottom = (nameRows ? below.length : Math.max(0, below.length - 1)) * rowHeight

  const axis = valueAxis(data, style, settings)
  const innerTop = margin.top + extraTop
  const innerHeight = plotHeight - extraTop - extraBottom
  const y = (hartree: number) =>
    innerTop + innerHeight - ((hartree * axis.factor - axis.low) / (axis.high - axis.low)) * innerHeight

  const gap = Math.max(6 * scale, style.level_thickness / 2 + 3 * scale)
  const labels = placeLabels({
    data,
    columns,
    placeOf,
    x,
    y,
    valueText: axis.valueText,
    rowHeight,
    linesAbove: above.length,
    linesBelow: below.length,
    close: Math.max(18 * scale, gap + Math.max(above.length, below.length) * rowHeight + 2 * scale),
  })

  return {
    style,
    ...text,
    ...theme,
    ...heading,
    ...axis,
    colours,
    colourAt,
    columns,
    legend,
    bottomNames,
    stepLines,
    stepRows,
    stepsBelow,
    margin,
    plotHeight,
    halfLevel,
    x,
    y,
    above,
    below,
    gap,
    labels,
  }
}

type Layout = ReturnType<typeof layoutProfile>

/** D181: the level under the pointer, and where its line is on the screen. */
function useHoveredLevel(data: Profiles) {
  const [pointed, setPointed] = useState<{ pathway: number; index: number; box: DOMRect; data: Profiles } | null>(null)
  return {
    hover: pointed?.data === data ? pointed : null, // forgotten when the profile changes
    show: (pathway: number, index: number, box: DOMRect) => setPointed({ pathway, index, box, data }),
    clear: () => setPointed(null),
  }
}

type Hovering = ReturnType<typeof useHoveredLevel>

/** The figure's title and, under it, what the energies are relative to. */
function ChartTitle({ layout }: { layout: Layout }) {
  const { margin, scale, fontSize, ink, soft, title, subtitle } = layout
  return (
    <>
      <text x={margin.left} y={18 * scale} fontSize={fontSize + 2} fontWeight={600} fill={ink}>
        {title}
      </text>
      <text x={margin.left} y={34 * scale} fontSize={fontSize} fill={soft}>
        {subtitle}
      </text>
    </>
  )
}

/** A sample of each pathway's line beside its name. */
function Legend({ layout, names }: { layout: Layout; names: string[] }) {
  const { style, legend, colours, scale, fontSize, rowHeight, ink } = layout
  return (
    <g aria-label="Legend">
      {names.map((name, i) => (
        <g key={i} transform={`translate(${legend.x}, ${legend.top + i * rowHeight})`}>
          <line
            x1={0}
            x2={20 * scale}
            y1={0.45 * fontSize}
            y2={0.45 * fontSize}
            stroke={colours[i]}
            strokeWidth={Math.max(2.5, style.connector_width * 1.5)}
            strokeDasharray={dashOf(style, i)}
          />
          <text x={26 * scale} y={0.82 * fontSize} fontSize={fontSize} fill={ink}>
            {name}
          </text>
        </g>
      ))}
    </g>
  )
}

/** The energy axis: grid lines, tick numbers and the axis title, as far as the style shows them. */
function EnergyAxis({ layout, type }: { layout: Layout; type: Profiles['type'] }) {
  const { style, margin, plotHeight, scale, fontSize, paint, ink, soft, yTicks, tickDigits, factor, unit, y } = layout
  return (
    <>
      {yTicks.map((tick) => (
        <g key={tick}>
          {style.grid && (
            <line
              x1={margin.left}
              x2={style.width - margin.right}
              y1={y(tick / factor)}
              y2={y(tick / factor)}
              stroke={tick === 0 ? paint.zero : paint.grid}
            />
          )}
          {style.y_axis && (
            <text
              x={margin.left - 6 * scale}
              y={y(tick / factor) + 0.36 * fontSize}
              fontSize={fontSize}
              textAnchor="end"
              fill={soft}
            >
              {tick.toFixed(tickDigits)}
            </text>
          )}
        </g>
      ))}
      {style.y_axis && (
        <text
          transform={`translate(${16 * scale}, ${margin.top + plotHeight / 2}) rotate(-90)`}
          fontSize={fontSize + 1}
          textAnchor="middle"
          fill={ink}
        >
          Δ{type} ({unit})
        </text>
      )}
    </>
  )
}

/** The node names along the bottom of each column, and the step names under them. */
function NamesBelow({ layout }: { layout: Layout }) {
  const { style, bottomNames, stepLines, stepRows, stepsBelow, scale, fontSize, rowHeight, ink, soft, x } = layout
  return (
    <>
      {bottomNames.map((here, slot) =>
        here.map((name, k) => {
          // The column's names end just over the step names; the lines after this name's under it.
          const after = here.slice(k + 1).reduce((sum, later) => sum + later.lines.length, 0)
          return (
            <text
              key={`${slot}:${name.id}`}
              x={x(slot)}
              y={style.height - 12 * scale - stepsBelow - (after + name.lines.length - 1) * rowHeight}
              fontSize={fontSize}
              textAnchor="middle"
              fill={here.length > 1 ? name.colour : ink}
            >
              <Lines lines={name.lines} x={x(slot)} row={rowHeight} />
            </text>
          )
        }),
      )}
      {stepLines.map(
        (lines, column) =>
          lines.length > 0 && (
            <text
              key={column}
              x={x(column)}
              y={style.height - 12 * scale - (stepRows - 1) * rowHeight}
              fontSize={fontSize}
              textAnchor="middle"
              fill={soft}
            >
              <Lines lines={lines} x={x(column)} row={rowHeight} />
            </text>
          ),
      )}
    </>
  )
}

/** The path from the end of one level to the start of the next, straight or curved. */
function connectorPath(style: ProfileStyle, x1: number, y1: number, x2: number, y2: number) {
  if (style.connector === 'straight') return `M ${x1} ${y1} L ${x2} ${y2}`
  const dx = (x2 - x1) / 2
  return `M ${x1} ${y1} C ${x1 + dx} ${y1} ${x2 - dx} ${y2} ${x2} ${y2}`
}

/** The pill in the middle of a direct connection. */
function NoTsTag({ layout, x, y }: { layout: Layout; x: number; y: number }) {
  const { scale, nameSize, paint } = layout
  return (
    <g aria-label="no TS">
      <rect
        x={x - 20 * scale}
        y={y - 17 * scale}
        width={40 * scale}
        height={14 * scale}
        rx={7 * scale}
        fill={paint.tagFill}
        stroke={paint.tagEdge}
      />
      <text x={x} y={y - 6.5 * scale} fontSize={nameSize} textAnchor="middle" fill={paint.tagText}>
        no TS
      </text>
    </g>
  )
}

type PathwayProps = { layout: Layout; profile: Profiles['profiles'][number]; pathway: number }

/** The lines joining one pathway's levels; none to or from a level without a value. */
function Connectors({ layout, profile, pathway }: PathwayProps) {
  const { style, colours, columns, halfLevel, x, y } = layout
  return profile.segments.map((segment, index) => {
    const from = profile.points[index]
    const to = profile.points[index + 1]
    if (from.relative === null || to.relative === null) return null
    const x1 = x(columns.slotOf(pathway, index)) + halfLevel
    const x2 = x(columns.slotOf(pathway, index + 1)) - halfLevel
    const y1 = y(from.relative)
    const y2 = y(to.relative)
    return (
      <g key={index} data-direct={segment.direct ? 'true' : undefined}>
        <path
          d={connectorPath(style, x1, y1, x2, y2)}
          fill="none"
          stroke={colours[pathway]}
          strokeWidth={segment.direct ? Math.max(2, style.connector_width) : style.connector_width}
          strokeDasharray={segment.direct ? '2 5' : dashOf(style, pathway)}
          strokeLinecap="round"
        />
        {segment.direct && style.edge_tags && <NoTsTag layout={layout} x={(x1 + x2) / 2} y={(y1 + y2) / 2} />}
      </g>
    )
  })
}

/** "n/a" at the top of the column of a point without a value, with the reason as its tooltip. */
function MissingPoint({ layout, point, x }: { layout: Layout; point: ProfilePoint; x: number }) {
  const { margin, scale, nameSize, paint } = layout
  return (
    <text x={x} y={margin.top + 10 * scale} fontSize={nameSize} textAnchor="middle" fill={paint.faint}>
      <title>
        {point.mismatch
          ? `Not the reference's atoms or charge: ${point.mismatch} (W-COMPARE)`
          : (point.message ?? point.species_message ?? 'no value')}
      </title>
      {point.label}: n/a
    </text>
  )
}

/** A point's short tag, such as TDTS, and the warning sign of its frequency check. */
function PointMarks({ layout, point, mark }: { layout: Layout; point: ProfilePoint; mark: string | undefined }) {
  const { paint } = layout
  return (
    <>
      {mark && <tspan fontWeight={700} fill={paint.mark}> {mark}</tspan>}
      {/* D154: a point the frequency job does not show to be what its role says. Left out of
          the saved figure (profileStyle.figureText). */}
      {point.check && (
        <tspan data-check="" fontWeight={700} fill={paint.check}>
          {' '}⚠<title>{point.check.message}</title>
        </tspan>
      )}
    </>
  )
}

type LevelProps = {
  layout: Layout
  point: ProfilePoint
  pathway: number
  index: number
  marks: ChartProps['marks']
}

/** The value and name above and below one level, with the point's marks. */
function LevelLabels({ layout, point, pathway, index, marks }: LevelProps) {
  const { above, below, labels, gap, fontSize, nameSize, rowHeight, soft, colourAt } = layout
  const label = labels.get(`${pathway}:${index}`)
  if (!label) return null
  const mark = marks?.get(`${pathway}:${index}`)
  const marked = Boolean(mark || point.check)
  const marksSpan = marked && <PointMarks layout={layout} point={point} mark={mark} />
  // The mark goes after the name, or after the value when the name is hidden or along the
  // bottom.
  const markOn: LabelLine = above.includes('name') || below.includes('name') ? 'name' : 'value'
  const sizeOf = (line: LabelLine) => (line === 'value' ? fontSize : nameSize)
  const textLines = (side: LabelLine[], from: number, offset: (k: number, line: LabelLine) => number) =>
    side.map((line, k) => (
      <text
        key={line}
        x={label.x}
        y={from + offset(k, line)}
        fontSize={sizeOf(line)}
        textAnchor="middle"
        fill={line === 'value' ? colourAt(pathway, index) : soft}
      >
        {line === 'value' ? label.value : label.name}
        {line === markOn && marksSpan}
      </text>
    ))
  const markLineHidden = !above.includes(markOn) && !below.includes(markOn)
  return (
    <>
      {textLines(above, label.above, (k) => -gap - k * rowHeight)}
      {textLines(below, label.below, (k, line) => gap + 0.85 * sizeOf(line) + k * rowHeight)}
      {markLineHidden && marked && (
        <text x={label.x} y={label.above - gap} fontSize={nameSize} textAnchor="middle">
          {marksSpan}
        </text>
      )}
    </>
  )
}

type InteractiveLevelProps = LevelProps & { pointing: Pointing | undefined; hovering: Hovering }

/** D181: what a level's group does when the chart can be pointed at. */
function levelHandlers({ pointing, hovering, point, pathway, index }: InteractiveLevelProps) {
  if (!pointing) return undefined
  return {
    className: 'profile-level',
    onPointerEnter: (event: PointerEvent<SVGGElement>) => {
      const line = event.currentTarget.querySelector('.profile-level-line')
      if (line) hovering.show(pathway, index, line.getBoundingClientRect())
    },
    onPointerLeave: () => hovering.clear(),
    onClick: () => {
      pointing.onSelect(point.id)
      pointing.onChoose?.(pathway, index, point)
    },
    onContextMenu: pointing.onMenu
      ? (event: MouseEvent<SVGGElement>) => {
          event.preventDefault()
          pointing.onMenu?.(pathway, index, point, { x: event.clientX, y: event.clientY })
        }
      : undefined,
  }
}

/** One point of a pathway: its level and labels, or "n/a" when it has no value. */
function Level(props: InteractiveLevelProps) {
  const { layout, point, pathway, index, pointing, hovering } = props
  const { style, scale, halfLevel, columns, colourAt, x, y } = layout
  const cx = x(columns.slotOf(pathway, index))
  if (point.relative === null) return <MissingPoint layout={layout} point={point} x={cx} />
  const levelY = y(point.relative)
  const hovered = hovering.hover?.pathway === pathway && hovering.hover.index === index
  // D181: on screen only, a wider target than the line, the selection's halo and the
  // hovered level drawn thicker.
  return (
    <g {...levelHandlers(props)}>
      {pointing && (
        <rect
          className="profile-hit"
          x={cx - halfLevel - 4 * scale}
          y={levelY - 9 * scale}
          width={2 * halfLevel + 8 * scale}
          height={18 * scale}
          fill="transparent"
        />
      )}
      {pointing?.selectedId === point.id && (
        <line
          className="profile-selected"
          x1={cx - halfLevel}
          x2={cx + halfLevel}
          y1={levelY}
          y2={levelY}
          strokeWidth={style.level_thickness + 9 * scale}
          strokeLinecap="round"
        />
      )}
      <line
        className={pointing ? `profile-level-line${hovered ? ' hovered' : ''}` : undefined}
        x1={cx - halfLevel}
        x2={cx + halfLevel}
        y1={levelY}
        y2={levelY}
        stroke={colourAt(pathway, index)}
        strokeWidth={hovered ? style.level_thickness * 1.6 + 1 : style.level_thickness}
        strokeLinecap="round"
      >
        {point.species.length > 0 && !pointing && (
          <title>
            {/* D69: the free species added or subtracted to balance this point */}
            {`${point.label} ${balanceText(point.species)}`}
          </title>
        )}
      </line>
      <LevelLabels {...props} />
    </g>
  )
}

/** D181: a dark tooltip beside a level, on its right unless the window ends there. */
function ProfileTip({ anchor, children }: { anchor: DOMRect; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null)
  const [place, setPlace] = useState<{ left: number; top: number; flipped: boolean } | null>(null)
  useLayoutEffect(() => {
    const box = ref.current?.getBoundingClientRect()
    if (!box) return
    const flipped = anchor.right + 14 + box.width > window.innerWidth - 8
    const left = flipped ? Math.max(8, anchor.left - 14 - box.width) : anchor.right + 14
    const top = Math.min(Math.max(8, anchor.top + anchor.height / 2 - 18), window.innerHeight - box.height - 8)
    setPlace({ left, top, flipped })
  }, [anchor])
  return createPortal(
    <div
      ref={ref}
      role="tooltip"
      className={`profile-tip${place?.flipped ? ' flipped' : ''}`}
      style={place ? { left: place.left, top: place.top } : { left: 0, top: 0, visibility: 'hidden' }}
    >
      {children}
    </div>,
    document.body,
  )
}

/** D181: what the tooltip says about a level: what it is, ΔX from the reference, a TS's barrier
 * of its step (D177) and the frequency check (D154). */
function PointTip({
  point,
  points,
  data,
  settings,
  reference,
  branchName,
}: {
  point: ProfilePoint
  points: ProfilePoint[]
  data: Profiles
  settings: Settings | null
  reference: string
  branchName: (id: string) => string | undefined
}) {
  const unit = settings?.energy_unit ?? 'kcal/mol'
  const value = (hartree: number) => `${minus(formatDelta(hartree, settings))} ${unit}`
  const branch = point.branch_id ? branchName(point.branch_id) : undefined
  const what = [
    point.is_ts ? 'TS' : null,
    point.kind === 'group' ? 'group' : null,
    point.step_name,
    branch ? `branch ${branch}` : null,
  ].filter(Boolean)
  const from = point.step_barrier_from == null ? undefined : points[point.step_barrier_from]
  const issues = point.check ? (point.check.issues ?? [point.check]) : []
  return (
    <>
      <div className="profile-tip-head">
        <b>{point.label}</b>
        {what.length > 0 && <span>{what.join(' · ')}</span>}
      </div>
      <div className="profile-tip-row">
        <span>
          Δ{data.type} (rel. {reference})
        </span>
        <span>{value(point.relative!)}</span>
      </div>
      {point.is_ts && point.step_barrier != null && from && (
        <div className="profile-tip-row">
          <span>
            Δ{data.type}‡ from {from.label}
          </span>
          <span>{value(point.step_barrier)}</span>
        </div>
      )}
      {point.species.length > 0 && (
        <div className="profile-tip-row">
          <span>Balanced with</span>
          <span>{balanceText(point.species)}</span>
        </div>
      )}
      {issues.map((issue) => (
        <div key={issue.code + issue.message} className="profile-tip-warn">
          ⚠ {issue.message}
        </div>
      ))}
      <div className="profile-tip-hint">Click to select it on the canvas</div>
    </>
  )
}

/** FR-EN-05, FR-EN-09: X(n) − X(ref) along each pathway, overlaid in branch colours. A direct
 * connection is a dotted connector, never a barrier (D53, INV-8), tagged "no TS" unless the style
 * hides the tags (D108). Drawn in the
 * profile style of the app's settings (D106), or in `style` when given (the style dialog's
 * preview). `size` sets the size on screen (zoom); the figure itself is always the style's. */
export function ProfileChart({
  data,
  colours: branchColours,
  names,
  settings,
  svgRef,
  marks,
  style: given,
  size,
  textScale = 1,
  pointing,
  dark = false,
  shifts,
  chosen,
}: ChartProps) {
  const hovering = useHoveredLevel(data)
  const style = given ?? styleOf(settings)
  const layout = layoutProfile({ data, style, settings, names, branchColours, chosen, shifts, textScale, dark })
  const svgStyle: CSSProperties | undefined = size && {
    width: size.width,
    height: size.height,
  }

  const { hover } = hovering
  const tipPoint = hover && data.profiles[hover.pathway]?.points[hover.index]
  const tip = pointing && tipPoint && tipPoint.relative !== null && (
    <ProfileTip anchor={hover.box}>
      <PointTip
        point={tipPoint}
        points={data.profiles[hover.pathway].points}
        data={data}
        settings={settings}
        reference={layout.referenceLabel}
        branchName={pointing.branchName}
      />
    </ProfileTip>
  )

  const chart = (
    <svg
      ref={svgRef}
      xmlns="http://www.w3.org/2000/svg"
      viewBox={`0 0 ${style.width} ${style.height}`}
      width={style.width}
      height={style.height}
      role="img"
      aria-label="Energy profile"
      fontFamily={layout.family}
      className="profile-chart"
      style={svgStyle}
    >
      {style.background === 'white' && !dark && (
        <rect x={0} y={0} width={style.width} height={style.height} fill="#ffffff" />
      )}
      {style.title && <ChartTitle layout={layout} />}
      {layout.legend.rows > 0 && <Legend layout={layout} names={names} />}
      <EnergyAxis layout={layout} type={data.type} />
      <NamesBelow layout={layout} />
      {data.profiles.map((profile, pathway) => (
        <g key={pathway} aria-label={`Profile ${names[pathway]}`}>
          <Connectors layout={layout} profile={profile} pathway={pathway} />
          {profile.points.map((point, index) => (
            <Level
              key={index}
              layout={layout}
              point={point}
              pathway={pathway}
              index={index}
              marks={marks}
              pointing={pointing}
              hovering={hovering}
            />
          ))}
        </g>
      ))}
    </svg>
  )
  return tip ? (
    <>
      {chart}
      {tip}
    </>
  ) : (
    chart
  )
}
