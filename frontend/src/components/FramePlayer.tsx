import type { ReactNode } from 'react'
import type { useFramePlayer } from '../framePlayer'

const SPEEDS = [1, 2, 5, 10, 20, 30]

/** D330c: the previous, play and next buttons, the slider and the speed list. `label` names
 * the slider and `noun` the buttons; `onUse` hears of every step, play or slide. */
export function FramePlayer({
  player,
  label,
  noun,
  speeds = SPEEDS,
  onUse,
  children,
}: {
  player: ReturnType<typeof useFramePlayer>
  label: string
  noun: string
  speeds?: number[]
  onUse?: () => void
  children?: ReactNode
}) {
  const { count, at, playing, speed } = player
  const move = (by: number) => {
    onUse?.()
    player.move(by)
  }
  return (
    <div className="step-controls">
      <button className="small" aria-label={`Previous ${noun}`} title={`Previous ${noun}`} onClick={() => move(-1)}>
        ◀
      </button>
      <button
        className="small"
        aria-label={playing ? 'Pause' : 'Play'}
        title={playing ? 'Pause' : 'Play'}
        onClick={() => {
          onUse?.()
          player.setPlaying(!playing)
        }}
        disabled={count < 2}
      >
        {playing ? '❚❚' : '▶'}
      </button>
      <button className="small" aria-label={`Next ${noun}`} title={`Next ${noun}`} onClick={() => move(1)}>
        ▶|
      </button>
      <input
        type="range"
        aria-label={label}
        min={0}
        max={count - 1}
        value={at}
        onChange={(event) => {
          onUse?.()
          player.show(Number(event.target.value))
        }}
      />
      <select aria-label="Speed" value={speed} onChange={(event) => player.setSpeed(Number(event.target.value))}>
        {speeds.map((s) => (
          <option key={s} value={s}>
            {s}/s
          </option>
        ))}
      </select>
      {children}
    </div>
  )
}
