import { useEffect, useState } from 'react'

/** D330c: which of `count` structures is shown, and playing through them. `index` may lie past
 * the end (the Inspect window's "the last one"); `at` is the structure that is then shown.
 * Nothing plays while `paused`. */
export function useFramePlayer(count: number, { paused = false } = {}) {
  const [index, setIndex] = useState(0)
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState(5)
  const at = Math.min(index, Math.max(count - 1, 0))

  useEffect(() => {
    if (!playing || count < 2 || paused) return
    const timer = setInterval(() => setIndex((i) => (Math.min(i, count - 1) + 1) % count), 1000 / speed)
    return () => clearInterval(timer)
  }, [playing, speed, count, paused])

  /** Stops playing and shows structure `i`. */
  const show = (i: number) => {
    setPlaying(false)
    setIndex(i)
  }
  const move = (by: number) => show((at + by + count) % count)
  return { count, at, index, setIndex, show, move, playing, setPlaying, speed, setSpeed }
}
