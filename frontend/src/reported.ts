/** What a paper reports for a node (D343), as the card, the node panel, the comparison and the
 * history say it. Never an energy of the app. */
import type { ReportedValue } from './api'
import { minus } from './cardEnergy.ts'

/** The words for how far the app could check a reported number (D343d). */
export function checkText(check: ReportedValue['check'], note: string): string {
  if (check === 'not_read') return `not read: ${note}`
  return {
    text: 'found on the page',
    not_in_text: "not found in the page's text, check it",
    picture: 'read from a figure, check it',
    unchecked: 'no page named, check it',
    user: 'corrected by you',
  }[check]
}

/** The checks that ask the person to look at the paper. */
export function needsLook(check: ReportedValue['check']): boolean {
  return check !== 'text' && check !== 'user'
}

/** The number as printed with its unit, and in kcal/mol when the paper's unit is another. */
export function printedText(entry: Pick<ReportedValue, 'printed' | 'unit' | 'value'>): string {
  if (entry.printed === null) return 'Not read'
  const printed = `${entry.printed} ${entry.unit}`
  if (entry.unit === 'kcal/mol' || entry.value === null) return printed
  return `${printed} (${minus(entry.value.toFixed(1))} kcal/mol)`
}

/** The line a node card shows for its first reported value, "+1" for each further set; null
 * without one. */
export function paperLine(reported: ReportedValue[] | undefined): { text: string; title: string } | null {
  const first = reported?.[0]
  if (!first) return null
  const more = new Set(reported.map((entry) => entry.set_id)).size - 1
  const value = first.value === null ? 'paper: not read' : `paper ${minus(first.value.toFixed(1))} kcal/mol`
  const title = [
    `${first.quantity} of “${first.name}” as a paper reports it, not an energy of this investigation`,
    first.citation,
    `Level: ${first.level}`,
    first.zero && `Zero: ${first.zero}`,
    first.value === null ? checkText(first.check, first.note) : '',
    more > 0 && 'The node panel lists the other sets.',
  ]
  return { text: more > 0 ? `${value} +${more}` : value, title: title.filter(Boolean).join('\n') }
}

function summary(entry: ReportedValue): string {
  const value = entry.printed === null ? 'not read' : `${entry.printed} ${entry.unit}`
  return `${entry.quantity} of “${entry.name}” ${value} (${entry.citation})`
}

/** A change of a node's reported values as one line of its history. */
export function reportedChange(before: ReportedValue[] | null, after: ReportedValue[] | null): string {
  const old = new Map((before ?? []).map((entry) => [entry.id, entry]))
  const now = new Set((after ?? []).map((entry) => entry.id))
  const said: string[] = []
  for (const entry of after ?? []) {
    const was = old.get(entry.id)
    if (!was) said.push(`added ${summary(entry)}`)
    else if (JSON.stringify(was) !== JSON.stringify(entry))
      said.push(`corrected ${summary(was)} to ${entry.printed ?? 'not read'}${was.note === entry.note ? '' : ', note changed'}`)
  }
  for (const entry of before ?? []) if (!now.has(entry.id)) said.push(`removed ${summary(entry)}`)
  return `Reported by papers: ${said.join('; ') || 'no change'}`
}
