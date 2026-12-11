// Loose shapes shared by components. API rows (runs, plans, devices, chat
// messages) arrive as JSON records whose fields vary by kind; components read
// them defensively, so they are typed as records rather than exact interfaces.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type Row = Record<string, any>
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type Callback = (...args: any[]) => any
