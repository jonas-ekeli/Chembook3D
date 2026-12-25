import { useViewportStore } from '@xyflow/react'
import { useContext, type CSSProperties, type MouseEvent } from 'react'
import { BuildContext, type OnStep } from '../buildContext'
import type { BuildWay } from '../canvasBuild'

const inColour = (colour: string | undefined) => ({ ['--build']: colour }) as CSSProperties

/** The buttons grow as the canvas is zoomed out, to twice their size, so they stay legible. */
const buttonScale = (zoom: number) => Math.round(Math.min(2, Math.max(1, 1 / zoom)) * 4) / 4

function WayButton({ way, named, onStep }: { way: BuildWay; named: boolean; onStep: OnStep | undefined }) {
  const after = way.side === 'after'
  const press = (event: MouseEvent) => {
    event.stopPropagation()
    onStep?.(way.side, way.id)
  }
  return (
    <button
      className={`small build-step${after ? ' primary' : ' before'} nodrag nopan`}
      title={way.title}
      aria-label={after ? `Add ${way.label} as the next step` : `Add ${way.label} before the first step`}
      onClick={press}
      onDoubleClick={(event) => event.stopPropagation()}
    >
      {after ? '+ Next' : '+ Before'}
      {named && ` ${way.label}`}
    </button>
  )
}

function WayButtons({ ways, onStep }: { ways: BuildWay[]; onStep: OnStep | undefined }) {
  const scale = useViewportStore((store) => buttonScale(store.transform[2]))
  return (
    <div className="build-mark build-steps" style={{ transform: `scale(${scale})` }}>
      {ways.map((way) => (
        <WayButton key={`${way.side}:${way.id}`} way={way} named={ways.length > 1} onStep={onStep} />
      ))}
    </div>
  )
}

/** Beside a card: the ring of a step of the pathway being built, the halo of the node pointed at
 * in the drawer, and the buttons that take it as a way on or in. */
export function BuildMark({ id }: { id: string }) {
  const marks = useContext(BuildContext)
  const mark = marks?.cards.get(id)
  if (!marks || !mark) return null
  return (
    <>
      {mark.step && <span className="build-mark build-ring" style={inColour(marks.colour)} />}
      {mark.pointed && <span className="build-mark build-halo" />}
      {mark.ways.length > 0 && <WayButtons ways={mark.ways} onStep={marks.onStep} />}
    </>
  )
}

/** Under an arrow the pathway being built follows. The saved image keeps an arrow's insides
 * whole but not the stylesheet, so the line's stroke is set only there and it is left unseen. */
export function BuildLine({ ids, path }: { ids: string[]; path: string }) {
  const marks = useContext(BuildContext)
  if (!marks || !ids.some((id) => marks.transitions.has(id))) return null
  return <path className="build-mark build-line" d={path} fill="none" style={inColour(marks.colour)} />
}
