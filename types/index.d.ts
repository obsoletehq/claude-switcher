export type Limit = { percent: number; left: string } | null
export type Account = {
  id: string
  name: string
  isCurrent: boolean
  five: Limit
  seven: Limit
}
/** Set when the chat was made in one account and spends another's limits. */
export type Foreign = { owner: string; payer: string } | null
export type Info = {
  accounts: Account[]
  foreign: Foreign
  owner: string | null
  ownerId: string | null
  meId: string | null
  swapped: boolean
  profile: string
  isFiled: boolean
}

declare module 'claude-code' {
  interface PluginState {
    'account-switcher': { info: Info | null; isFolded: boolean }
  }
}
