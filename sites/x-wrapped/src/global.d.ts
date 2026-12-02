import type { Cohort, UserWrapped } from '../lib/types.ts'

declare global {
  interface Window {
    WRAPPED_COHORT?: Cohort
    WRAPPED_DATA?: UserWrapped
  }
}

export {}
