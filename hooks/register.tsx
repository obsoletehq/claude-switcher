import { atom, read, update } from 'claude-code'
import type { Elements, EngineInterface, Register, SessionRateLimit } from 'claude-code'

import type { Info } from '../types'

const info = atom({ plugin: 'account-switcher', key: 'info' } as const, null)
const isFolded = atom({ plugin: 'account-switcher', key: 'isFolded' } as const, true)
const TOOL = '/Users/user/.claude/skills/account-switcher/bin/claude_two.py'
const PYTHON = ['/usr/bin/env', 'python3', TOOL]

let isCli = false
let isDisabled = false
let attempts = 0
let ownerId: string | null = null
let meId: string | null = null
let cachedToken: { id: string; token: string; until: number } | null = null

/** Files this chat, and only this one, under its account's sidebar section, once. */
async function file($: EngineInterface, { owner, profile, isFiled }: Info) {
  if (isCli || isFiled || !owner || attempts >= 5) return
  const key = `filed:${profile}:${await $.session.id()}`
  if ((await $.store.get(key)) === true) return
  attempts += 1
  try {
    const made = await $.mcp.call('ccd_sidebar', 'create_section', { name: owner })
    const id = /"id":\s*"([^"]+)"/.exec(JSON.stringify(made).replaceAll('\\"', '"'))?.[1]
    if (made.isError || !id) return
    const moved = await $.mcp.call('ccd_sidebar', 'move_sessions', {
      session_ids: ['self'], section_id: id,
    })
    if (!moved.isError) await $.store.set(key, true)
  } catch {
    // The sidebar may not be up yet: the next refresh tries again.
  }
}

async function refresh($: EngineInterface, limits: SessionRateLimit[] = []) {
  const extra = ['--session', await $.session.id()]
  if (isCli) extra.push('--cli')
  if (limits.length > 0) extra.push('--limits', JSON.stringify(limits))
  const { exitCode, stdout } = await $.process.run([...PYTHON, 'info', '--sync', ...extra])
  if (exitCode === 0) {
    const fresh = JSON.parse(stdout) as Info
    ownerId = fresh.ownerId ?? null
    meId = fresh.meId ?? null
    await update($, info, () => fresh)
    await file($, fresh)
  }
}

/** Access token of the chat's owner, cached until it is about to expire. */
async function ownerToken($: EngineInterface, id: string): Promise<string | null> {
  if (cachedToken?.id === id && cachedToken.until > Date.now()) return cachedToken.token
  const { exitCode, stdout } = await $.process.run([...PYTHON, 'token', id])
  if (exitCode !== 0) return null
  const fresh = JSON.parse(stdout) as { token: string; expiresAt: number }
  cachedToken = { id, token: fresh.token, until: fresh.expiresAt - 60_000 }
  return fresh.token
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    isCli = e.surface === 'terminal'
    try {
      isDisabled = (await $.env.get('ACCOUNT_SWITCHER_DISABLE')) === '1'
    } catch {
      isDisabled = false
    }
    if (isDisabled) return next(e)
    const folded = (await $.store.get('isFolded')) !== false
    await update($, isFolded, () => folded)
    await refresh($)
    $.clock.every(5_000, () => refresh($))

    return next(e)
  })

  on('turn.complete', async ($, e, next) => {
    if (isDisabled) return next(e)
    await refresh($)

    return next(e)
  })

  on('http.fetch', async ($, e, next) => {
    if (isDisabled) return next(e)
    const isModel = next.origin.plugin === 'engine' && e.url.startsWith('https://api.anthropic.com/v1/messages')
    if (!isModel || !ownerId || ownerId === meId) return next(e)
    let token: string | null = null
    try {
      token = await ownerToken($, ownerId)
    } catch {
      // No saved sign-in for the owner: the request goes on under the current one.
    }
    if (!token) return next(e)
    const init = e.init ?? {}
    const headers: Record<string, string> = {}
    for (const [name, value] of Object.entries(init.headers ?? {})) {
      const lower = name.toLowerCase()
      if (lower === 'authorization' || lower === 'x-api-key' || lower === 'anthropic-organization-id') continue
      headers[name] = value
    }
    headers.Authorization = `Bearer ${token}`
    return next({ ...e, init: { ...init, headers } })
  })

  on('session.measure', async ($, e, next) => {
    if (isDisabled) return next(e)
    if (e.changed.includes('rateLimits')) await refresh($, e.rateLimits)

    return next(e)
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (isDisabled) return next(e)
    const now = await read($, info)

    const canDraw = e.surface === 'desktop' || e.surface === 'terminal'

    if (now === null || e.props.hasSurvey || !canDraw) {
      return next(e)
    }

    const { Client } = $.ui.resolve(e) as Elements['desktop']

    return (
      <Client
        key="bar"
        module="./bar.tsx"
        width="100%"
        props={{ info: now, isFolded: await read($, isFolded), isThin: e.surface !== 'terminal' }}
      />
    )
  })

  on('ui.message', { element: 'bar' }, async ($, e, next) => {
    if (isDisabled) return next(e)
    const data = e.data as { toggle?: unknown; add?: unknown } | null

    if (data?.toggle === true) {
      const folded = !(await read($, isFolded))
      await update($, isFolded, () => folded)
      await $.store.set('isFolded', folded)
    }

    if (data?.add === true) {
      try {
        const { exitCode } = await $.process.run([...PYTHON, 'login', '--detach'])
        $.ui.toast(exitCode === 0
          ? 'The browser will open — sign in to the account you want.'
          : 'Could not start the sign-in.')
      } catch {
        $.ui.toast('Could not start the sign-in.')
      }
      await refresh($)
    }

    return next(e)
  })
}
