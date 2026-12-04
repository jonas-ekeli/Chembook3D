import { useCallback, useEffect, useState } from 'react'
import { api, type SagaRule, type SagaRuleChoice, type SagaRuleLimits } from '../api'
import { errorText } from '../util'

// D306, A223: the person's standing rules for Saga, in the Saga tab (ServerPanel.tsx). A rule
// approves in advance that Claude takes the top of a running scan that has clearly passed it.
// Only this page sets or ends a rule; every use is listed under it.

const CHOICE_TEXT: Record<SagaRuleChoice, string> = {
  stop: 'Stop the scan and salvage it',
  keep_running: 'Keep the scan running, from a snapshot',
}
const STATE_TEXT: Record<SagaRule['state'], string> = {
  active: 'Active',
  ended: 'Ended by you',
  expired: 'Expired',
  used_up: 'All uses taken',
}

function when(iso: string): string {
  return new Date(iso).toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

export function StandingRules() {
  const [rules, setRules] = useState<SagaRule[]>([])
  const [limits, setLimits] = useState<SagaRuleLimits | null>(null)
  const [choice, setChoice] = useState<SagaRuleChoice>('stop')
  const [hours, setHours] = useState('24')
  const [uses, setUses] = useState('2')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [loaded, setLoaded] = useState(false)

  const load = useCallback(async () => {
    try {
      const found = await api.sagaRules()
      setRules(found.rules)
      setLimits(found.limits)
      setError(null)
      return found.limits
    } catch (err) {
      setError(errorText(err))
      return null
    }
  }, [])

  useEffect(() => {
    void load().then((found) => {
      if (found) {
        setChoice(found.default_choice)
        setHours(String(found.default_hours))
        setUses(String(found.default_uses))
      }
      setLoaded(true)
    })
  }, [load])

  const active = rules.some((rule) => rule.state === 'active')
  const maxHours = limits?.max_hours ?? 168
  const maxUses = limits?.max_uses ?? 10
  const hoursNumber = Number(hours)
  const usesNumber = Number(uses)
  const valid =
    Number.isInteger(hoursNumber) &&
    hoursNumber >= 1 &&
    hoursNumber <= maxHours &&
    Number.isInteger(usesNumber) &&
    usesNumber >= 1 &&
    usesNumber <= maxUses

  async function run(action: () => Promise<unknown>) {
    setBusy(true)
    setError(null)
    try {
      await action()
    } catch (err) {
      setError(errorText(err))
    }
    await load()
    setBusy(false)
  }

  return (
    <details className="saga-rules" data-testid="saga-rules">
      <summary>Standing rules{active ? ' (one active)' : ''}</summary>
      <p className="muted small">
        A standing rule lets Claude take the top of a running scan that has clearly passed its top, without asking you
        each time. It applies to this investigation only. Only you can set or end it here, and every use is recorded
        below.
      </p>
      <form
        className="saga-rule-form"
        aria-label="Set a standing rule"
        onSubmit={(event) => {
          event.preventDefault()
          void run(() => api.createSagaRule({ choice, hours: hoursNumber, uses: usesNumber }))
        }}
      >
        <fieldset disabled={active || busy || !loaded}>
          <legend className="muted small">When the scan has clearly passed its top</legend>
          {(limits?.choices ?? (['stop', 'keep_running'] as SagaRuleChoice[])).map((value) => (
            <label key={value} className="check">
              <input
                type="radio"
                name="saga-rule-choice"
                checked={choice === value}
                onChange={() => setChoice(value)}
              />{' '}
              {CHOICE_TEXT[value]}
            </label>
          ))}
          <div className="saga-rule-numbers">
            <label className="field">
              <span>Hours (1 to {maxHours})</span>
              <input
                type="number"
                min={1}
                max={maxHours}
                value={hours}
                onChange={(event) => setHours(event.target.value)}
              />
            </label>
            <label className="field">
              <span>Uses (1 to {maxUses})</span>
              <input
                type="number"
                min={1}
                max={maxUses}
                value={uses}
                onChange={(event) => setUses(event.target.value)}
              />
            </label>
            <button type="submit" className="primary" disabled={!valid}>
              Set rule
            </button>
          </div>
        </fieldset>
        {active && <p className="muted small">A rule is active; end it to set another.</p>}
      </form>
      {error && (
        <p role="alert" className="error small">
          {error}
        </p>
      )}
      {rules.length > 0 && (
        <ul className="saga-rule-list" aria-label="Standing rules">
          {rules.map((rule) => (
            <li key={rule.id} data-state={rule.state}>
              <div className="saga-rule-head">
                <strong>{STATE_TEXT[rule.state]}</strong>
                <span>{CHOICE_TEXT[rule.choice]}</span>
                <span className="spacer" />
                {rule.state === 'active' && (
                  <button className="danger" disabled={busy} onClick={() => void run(() => api.endSagaRule(rule.id))}>
                    End rule
                  </button>
                )}
              </div>
              <div className="muted small">
                Set {when(rule.created_at)} · {rule.state === 'active' ? 'ends' : 'ended or ends'}{' '}
                {when(rule.ended_at ?? rule.expires_at)} · {rule.uses.length} of {rule.uses_allowed} uses
              </div>
              {rule.uses.length > 0 && (
                <ul className="saga-rule-uses">
                  {rule.uses.map((use) => (
                    <li key={use.use} className="small">
                      {when(use.at)} · {use.node_label ?? use.node_id ?? 'a node'} ({use.attempt}) ·{' '}
                      {use.done ?? (use.state === 'reserved' ? 'in progress' : 'done')}
                    </li>
                  ))}
                </ul>
              )}
            </li>
          ))}
        </ul>
      )}
    </details>
  )
}
