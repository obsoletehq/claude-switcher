import type { ClientSurface } from 'claude-code'

import type { Account, Info, Limit } from '../types'

type Props = { info: Info; isFolded: boolean; isThin: boolean }

const GAP = 3
/** Cells each of the two icons takes, its glyph at the right end. */
const ICON = 3
/** Cells from the right edge where the arrow's clicks end and the plus's begin: midway. */
const SPLIT = 2.1
/** The app's own usage colors: amber for the 5-hour window, blue for the week. */
const FILL = { '5h': '#fbb316', '7d': '#257de0' }
const short = (limit: Limit) => (limit === null ? '–' : `${limit.percent}%`)
const title = (account: Account, isUsed: boolean) => `${isUsed ? '● ' : ''}${account.name}`
const PER_ROW = 3

/** One label per account, shortened until they all fit beside the arrow. */
function labelsFor(accounts: Account[], columns: number, isUsed: (account: Account) => boolean): string[] {
  const room = (columns || 100) - 2 * ICON
  const fits = (labels: string[]) =>
    labels.reduce((sum, label) => sum + label.length + GAP, 0) <= room
  const full = accounts.map(a => `${title(a, isUsed(a))} ${short(a.five)} · ${short(a.seven)}`)
  if (fits(full)) return full
  const brief = accounts.map(a => `${title(a, isUsed(a))} ${short(a.five)}`)
  if (fits(brief)) return brief
  const each = Math.max(3, Math.floor(room / accounts.length) - GAP - 5)
  return accounts.map(a => `${isUsed(a) ? '● ' : ''}${a.name.slice(0, each)} ${short(a.five)}`)
}

/** Which account's name is at this column, if any. */
function accountAt(accounts: Account[], labels: string[], x: number): string | null {
  let start = 0
  for (const [index, label] of labels.entries()) {
    const end = start + label.length
    if (x >= start && x < end) return accounts[index]?.id ?? null
    start = end + GAP
  }
  return null
}

type State = {
  hovered: string | null
  /** Whose limits the hover shows; stays while they close. */
  shown: string | null
  isInside: boolean
  /** 0 to 1: how far the hover's limits and the whole bar are open. */
  peek: number
  open: number
  goal: number
  isMoving: boolean
}

const FRAME_MS = 16
const FRAMES = 13
const approach = (from: number, to: number, step: number) =>
  from < to ? Math.min(to, from + step) : Math.max(to, from - step)
const ease = (t: number) => t * t * (3 - 2 * t)

export default function Bar(props: Props, surface: ClientSurface<State>) {
  const { Box, Text } = surface.elements
  const { accounts } = props.info
  const usedId = props.info.swapped ? props.info.ownerId : props.info.meId
  const isUsed = (account: Account) => (usedId ? account.id === usedId : account.isCurrent)
  const labels = labelsFor(accounts, surface.columns, isUsed)
  const goal = props.isFolded ? 0 : 1
  const state: State = surface.state ?? {
    hovered: null, shown: null, isInside: false, peek: 0, open: goal, goal, isMoving: false,
  }

  const change = (part: Partial<State>) => {
    const now = surface.state ?? state
    const next = { ...now, ...part }
    const isSettled = next.open === next.goal && next.peek === (next.hovered === null ? 0 : 1)
    surface.setState({ ...next, isMoving: !isSettled })
    if (isSettled || now.isMoving) return
    const stop = surface.every(FRAME_MS, () => {
      const at = surface.state ?? next
      const step = surface.isMotionReduced ? 1 : 1 / FRAMES
      const target = at.hovered === null ? 0 : 1
      const open = approach(at.open, at.goal, step)
      const peek = approach(at.peek, target, step)
      const isMoving = open !== at.goal || peek !== target
      if (!isMoving) stop()
      surface.setState({ ...at, open, peek, isMoving })
    })
  }

  if (state.goal !== goal) change({ goal, hovered: null })

  surface.onPointer(event => {
    const now = surface.state ?? state
    if (event.type === 'down') {
      if (event.button === 'left') {
        const fromRight = (surface.columns || 100) - (event.fine?.x ?? event.x)
        // The icons sit on the names' row: the first when open, the last when folded.
        const isIconRow = now.goal === 1 ? event.y <= 1 : event.y >= surface.rows - 2
        const isAdd = isIconRow && fromRight > SPLIT && fromRight <= SPLIT + ICON
        surface.post(isAdd ? { add: true } : { toggle: true })
      }
      return
    }
    if (event.type === 'leave') {
      change({ hovered: null, isInside: false })
      return
    }
    if (event.type === 'up') return
    // The limits open above the names: over them, keep what is shown.
    const isOverLimits = now.hovered !== null && event.y < surface.rows - 2
    const isPeeking = event.type === 'move' && now.goal === 0
    const hovered = isPeeking && !isOverLimits ? accountAt(accounts, labels, event.x) : now.hovered
    if (now.isInside && hovered === now.hovered) return
    change({ hovered, shown: hovered ?? now.shown, isInside: true })
  })

  /** Two rows of limits, open by `t`; at rest they take their own height. */
  const reveal = (t: number, rows: unknown) =>
    t === 0 ? null : (
      <Box
        flexDirection="column"
        width="100%"
        overflow="hidden"
        {...(t < 1 ? { height: props.isThin ? 2 * ease(t) : Math.round(2 * ease(t)) } : {})}
      >
        {rows as never}
      </Box>
    )

  const bar = (name: keyof typeof FILL, limit: Limit, fill: number) => (
    <Box gap={1} alignItems="center">
      <Box width={3}>
        <Text dimColor>{name}</Text>
      </Box>
      <Box flexGrow={1} height={props.isThin ? 0.3 : 1} backgroundColor={props.isThin ? `${FILL[name]}26` : 'promptBorder'}>
        <Box
          width={`${Math.round(Math.min(100, limit?.percent ?? 0) * fill)}%`}
          height={props.isThin ? 0.3 : 1}
          backgroundColor={FILL[name]}
        />
      </Box>
      <Box width={5} justifyContent="flex-end">
        <Text bold>{short(limit)}</Text>
      </Box>
      <Box width={7} justifyContent="flex-end">
        <Text dimColor>{limit?.left ?? ''}</Text>
      </Box>
    </Box>
  )

  /** One icon on the names' row; `lift` moves its glyph up, in rows, onto the plus's middle. */
  const icon = (key: string, glyph: string, lift = 0) => {
    const spacer = <Box height={2 * Math.abs(lift)} flexShrink={0} />
    const isMoved = props.isThin && lift !== 0
    return (
      <Box key={key} flexDirection="column" width={ICON} height={1} flexShrink={0} alignItems="flex-end" justifyContent="center">
        {isMoved && lift < 0 ? spacer : null}
        <Text size="heading" dimColor hover={{ dimColor: false, bold: true }}>{glyph}</Text>
        {isMoved && lift > 0 ? spacer : null}
      </Box>
    )
  }
  // The font draws the down arrow near the baseline and the up arrow near the top.
  const icons = (isOpen: boolean) => (
    <Box flexShrink={0}>
      {icon('add', '+')}
      {isOpen ? icon('fold', '⌄', 0.2) : icon('fold', '⌃', -0.24)}
    </Box>
  )

  if (state.open > 0 || goal === 1) {
    const perRow = Math.min(PER_ROW, Math.max(1, accounts.length))
    const rows = Array.from({ length: Math.ceil(accounts.length / perRow) }, (_, row) =>
      accounts.slice(row * perRow, (row + 1) * perRow),
    )

    return (
      <Box flexDirection="column" width="100%">
        <Box gap={GAP} alignItems="flex-start" width="100%">
          <Box flexDirection="column" flexGrow={1}>
            {rows.map(row => (
              <Box gap={GAP} width="100%">
                {row.map(account => (
                  <Box flexDirection="column" width={`${Math.floor(94 / perRow)}%`}>
                    <Text bold={isUsed(account)}>{title(account, isUsed(account))}</Text>
                    {reveal(state.open, [
                      bar('5h', account.five, ease(state.open)),
                      bar('7d', account.seven, ease(state.open)),
                    ])}
                  </Box>
                ))}
              </Box>
            ))}
          </Box>
          {icons(true)}
        </Box>
      </Box>
    )
  }

  const shown = accounts.find(account => account.id === state.shown)

  return (
    <Box flexDirection="column" width="100%">
      {shown
        ? reveal(state.peek, [
            bar('5h', shown.five, ease(state.peek)),
            bar('7d', shown.seven, ease(state.peek)),
          ])
        : null}
      <Box width="100%" gap={GAP} alignItems="center">
        {accounts.map((account, index) => (
          <Box width={labels[index]?.length ?? 0} flexShrink={0}>
            <Text
              bold={isUsed(account)}
              dimColor={!isUsed(account) && state.hovered !== account.id}
              wrap="truncate-end"
            >
              {labels[index]}
            </Text>
          </Box>
        ))}
        <Box flexGrow={1} justifyContent="flex-end">
          {icons(false)}
        </Box>
      </Box>
    </Box>
  )
}
