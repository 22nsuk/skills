// The `$.state` values this mod keeps for a session. `claude plugin validate`
// holds every `$.state` key hooks/register.js names to this contract.

/**
 * Whether this mod registered /handoff earlier in this session. Survives a
 * reload of the module, so the next load recognizes its own leftover
 * registration, which the engine lists without naming the plugin.
 */
export type OwnsCommand = boolean

declare module 'claude-code' {
  interface PluginState {
    'manual-handoff': { ownsCommand: OwnsCommand }
  }
}
