import { createContext, useMemo } from 'react'
import { cardMarks, type BuildSide, type CanvasBuild, type CardMark } from './canvasBuild'

export type OnStep = (side: BuildSide, id: string) => void
type Marks = {
  cards: Map<string, CardMark>
  transitions: Set<string>
  /** The pathway's colour; undefined while only a node is pointed at. */
  colour: string | undefined
  onStep: OnStep | undefined
}

/** D344: what is marked on the canvas. A context of its own, so only the marks are drawn again
 * when it changes, never the cards or their data. */
export const BuildContext = createContext<Marks | null>(null)

/** The value of `BuildContext`; null while nothing is being built or pointed at. */
export function useBuildMarks(
  build: CanvasBuild | null | undefined,
  drawnAs: Map<string, string>,
  onStep: OnStep | undefined,
): Marks | null {
  return useMemo(
    () =>
      build
        ? {
            cards: cardMarks(build, drawnAs),
            transitions: new Set(build.pathway?.transitions),
            colour: build.pathway?.colour,
            onStep,
          }
        : null,
    [build, drawnAs, onStep],
  )
}
