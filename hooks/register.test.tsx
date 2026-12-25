import { expect, test } from 'claude-code/testing'

const INFO = {
  foreign: null as unknown,
  owner: 'first',
  profile: 'Claude',
  isFiled: true,
  accounts: [
    { id: 'a', name: 'first', isCurrent: true, five: { percent: 49, left: '2h 50m' }, seven: { percent: 46, left: '' } },
    { id: 'b', name: 'second', isCurrent: false, five: null, seven: { percent: 63, left: '5d 2h' } },
  ],
}

test('draws both accounts, folds, and offers no switching', async ($, on) => {
  const ran: string[] = []
  on('process.run', (_, e) => {
    ran.push(e.argv.slice(3).join(' '))
    return { value: { exitCode: 0, stdout: JSON.stringify(INFO), stderr: '' } } as never
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.measure', (_, e) => ({ changed: e.changed }))
  on('ui.message', () => ({}))
  on('session.id', () => ({ value: 'chat-id' }) as never)
  on('ui.toast', () => ({ value: undefined }) as never)
  on('turn.complete', (() => ({})) as never)
  const stored = new Map<string, unknown>([['isFolded', false]])
  on('store.get', (_, e) => ({ value: stored.get(e.key) }) as never)
  on('store.set', (_, e) => {
    stored.set(e.key, e.value)
    return { value: undefined } as never
  })
  const calls: string[] = []
  on('mcp.call', (_, e: any) => {
    calls.push(JSON.stringify([e.tool, e.args]))
    return { value: { content: [{ type: 'text', text: '{"id":"cg-1","kind":"manual"}' }] } } as never
  })
  on('clock.every', () => ({ deny: 'no timer in the test' }) as never)
  on('env.get', (_, e) => ({ value: e.name === 'ACCOUNT_SWITCHER_ENABLE' ? '1' : undefined }) as never)
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })

  for (const surface of ['desktop', 'terminal'] as const) {
    const ui: any = await $.ui.mount({
      plugin: 'account-switcher', component: 'AbovePrompt', surface, props: { hasSurvey: false, bodyColumns: 100 },
    } as never)
    const text = async (pattern: RegExp) => (await ui.find({ type: 'Text', text: pattern, in: 'bar' }))?.text
    const click = () => ui.pointer({ type: 'down', x: 1, y: 0, button: 'left' })

    expect(await text(/^● first/)).toBe('● first')
    expect(await text(/5d 2h/)).toBe('5d 2h')
    await click()
    await ui.advance(400)
    expect(await text(/^● first/)).toBe('● first 49% · 46%')
    expect(await text(/2h 50m/)).toBe(undefined)
    await ui.pointer({ type: 'move', x: 3, y: 0 })
    await ui.advance(400)
    expect(await text(/2h 50m/)).toBe('2h 50m')
    await ui.pointer({ type: 'leave', x: 3, y: 0 })
    await ui.advance(400)
    expect(await text(/2h 50m/)).toBe(undefined)
    await ui.pointer({ type: 'move', x: 24, y: 0 })
    await ui.advance(400)
    expect(await text(/5d 2h/)).toBe('5d 2h')
    await ui.pointer({ type: 'leave', x: 24, y: 0 })
    await ui.advance(400)
    expect(await ui.find({ type: 'Button' })).toBe(undefined)
    await click()
    await ui.advance(400)
    expect(await text(/^● first/)).toBe('● first')
    await click()
    await ui.advance(100)
    const half = await ui.findAll({ type: 'Box', in: 'bar' })
    const heights = half.map((box: any) => box.props.height).filter((h: any) => h > 0.3 && h < 2)
    if (surface === 'desktop') expect(heights.length > 0).toBe(true)
    await ui.advance(400)
    expect(await text(/^● first/)).toBe('● first 49% · 46%')
    await click()
    await ui.advance(400)
    await ui.unmount()
  }
  expect(ran.some(line => line.startsWith('switch'))).toBe(false)
  expect(ran[0]).toBe('info --sync --session chat-id')
  // A chat already in a section stays there; an unfiled one is filed once.
  expect(calls.length).toBe(0)
  INFO.isFiled = false
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  expect(calls.length).toBe(2)
  expect(calls[1]?.includes('"self"') && calls[1]?.includes('cg-1')).toBe(true)

  INFO.foreign = { owner: 'second', payer: 'first' }
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  expect(ran.at(-1)).toBe('info --sync --session chat-id --cli')
  const ui: any = await $.ui.mount({
    plugin: 'account-switcher', component: 'AbovePrompt', surface: 'desktop', props: { hasSurvey: false, bodyColumns: 100 },
  } as never)
  expect((await ui.find({ type: 'Text', text: /Chat from/, in: 'bar' }))?.text).toBe(undefined)
  const before = ran.length
  await ui.pointer({ type: 'down', x: 40, y: 0, button: 'left' })
  await ui.pointer({ type: 'down', x: 40, y: 0, button: 'left' })
  expect(ran.length).toBe(before)
  await ui.unmount()

  // Six accounts: all shown open, all named and hoverable when folded.
  INFO.foreign = null
  INFO.accounts = Array.from({ length: 6 }, (_, n) => ({
    id: `id${n}`, name: `account-num-${n}`, isCurrent: n === 0,
    five: { percent: 10 + n, left: `${n}h 1m` }, seven: { percent: 20 + n, left: '' },
  }))
  await $.session.start({ cwd: '/', surface: null, isInteractive: false })
  const many: any = await $.ui.mount({
    plugin: 'account-switcher', component: 'AbovePrompt', surface: 'desktop', props: { hasSurvey: false, bodyColumns: 100 },
  } as never)
  await many.resize({ columns: 100, rows: 3 })
  expect((await many.findAll({ type: 'Text', text: /account-num-/, in: 'bar' })).length).toBe(6)
  await many.pointer({ type: 'down', x: 40, y: 0, button: 'left' })
  await many.advance(400)
  const names = await many.findAll({ type: 'Text', text: /1\d%/, in: 'bar' })
  expect(names.length).toBe(6)
  const widths = names.map((name: any) => name.text.length)
  expect(widths.reduce((a: number, b: number) => a + b + 3, 0) <= 100).toBe(true)
  const x = widths.slice(0, 4).reduce((a: number, b: number) => a + b + 3, 0) + 1
  await many.pointer({ type: 'move', x, y: 0 })
  await many.advance(400)
  expect((await many.find({ type: 'Text', text: /^4h 1m$/, in: 'bar' }))?.text).toBe('4h 1m')
  // The two icons at the right edge: the arrow folds, the plus signs in.
  const logins = () => ran.filter(line => line === 'login --detach').length
  const isOpen = async () =>
    (await many.findAll({ type: 'Text', text: /^7d$/, in: 'bar' })).length === 6
  expect(await isOpen()).toBe(false)
  await many.pointer({ type: 'leave', x, y: 0 })
  await many.advance(400)
  await many.resize({ columns: 100, rows: 1 })
  await many.pointer({ type: 'down', x: 99, y: 0, button: 'left' })
  await many.advance(400)
  expect(await isOpen()).toBe(true)
  expect(logins()).toBe(0)
  await many.resize({ columns: 100, rows: 6 })
  await many.pointer({ type: 'down', x: 96, y: 0, button: 'left' })
  await many.advance(400)
  expect(await isOpen()).toBe(true)
  expect(logins()).toBe(1)
  await many.pointer({ type: 'down', x: 99, y: 0, button: 'left' })
  await many.advance(400)
  expect(await isOpen()).toBe(false)
  await many.resize({ columns: 100, rows: 1 })
  await many.pointer({ type: 'down', x: 96, y: 0, button: 'left' })
  await many.advance(400)
  expect(await isOpen()).toBe(false)
  expect(logins()).toBe(2)
  await many.unmount()
})
