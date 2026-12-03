// D300: the outline's width, which the person drags: 200 to 600 px and never more than half the
// window, 270 px at first. Remembered by the browser.
export const OUTLINE_WIDTH_KEY = 'chembook3d.outlineWidth'
export const OUTLINE_DEFAULT = 270
export const OUTLINE_MIN = 200
export const OUTLINE_MAX = 600

/** The widest the outline may be in a window this wide (never under the minimum). */
export function outlineMax(windowWidth: number): number {
  return Math.max(OUTLINE_MIN, Math.min(OUTLINE_MAX, Math.floor(windowWidth / 2)))
}

export function clampOutlineWidth(width: number, windowWidth: number): number {
  if (!Number.isFinite(width)) return Math.min(OUTLINE_DEFAULT, outlineMax(windowWidth))
  return Math.round(Math.min(outlineMax(windowWidth), Math.max(OUTLINE_MIN, width)))
}

export function loadOutlineWidth(windowWidth: number): number {
  try {
    const stored = Number(JSON.parse(localStorage.getItem(OUTLINE_WIDTH_KEY) ?? 'null'))
    if (Number.isFinite(stored) && stored > 0) return clampOutlineWidth(stored, windowWidth)
  } catch {
    // the browser keeps nothing: the usual width
  }
  return clampOutlineWidth(OUTLINE_DEFAULT, windowWidth)
}

export function saveOutlineWidth(width: number): void {
  try {
    localStorage.setItem(OUTLINE_WIDTH_KEY, JSON.stringify(width))
  } catch {
    // the browser keeps nothing; the sidebar still resizes
  }
}
