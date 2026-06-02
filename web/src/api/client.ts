export interface User {
  id: string
  email: string
  tenant_id: string
}

export interface JsonSchemaProp {
  type?: string
  'x-secret'?: boolean
}

export interface JsonSchema {
  type?: string
  properties?: Record<string, JsonSchemaProp>
  required?: string[]
}

export interface ConnectorCatalogEntry {
  name: string
  role: 'source' | 'destination'
  config_schema: JsonSchema
  supported_strategies?: string[]
  supported_write_modes?: string[]
  supported_delete_strategies?: string[]
}

export interface Connection {
  id: string
  name: string
  role: string
  connector: string
  config: Record<string, unknown>
}

export interface TestResult {
  ok: boolean
  error: string | null
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    credentials: 'include',
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  if (!res.ok) {
    let detail: string | undefined
    try {
      detail = (await res.json())?.detail
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, detail ?? res.statusText)
  }
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

export const api = {
  login: (email: string, password: string) =>
    request<User>('POST', '/auth/login', { email, password }),
  logout: () => request<void>('POST', '/auth/logout'),
  me: () => request<User>('GET', '/me'),

  catalogConnectors: () => request<ConnectorCatalogEntry[]>('GET', '/catalog/connectors'),

  listConnections: () => request<Connection[]>('GET', '/connections'),
  createConnection: (body: {
    name: string
    role: string
    connector: string
    config: Record<string, unknown>
  }) => request<Connection>('POST', '/connections', body),
  deleteConnection: (id: string) => request<void>('DELETE', `/connections/${id}`),
  testConnection: (id: string) => request<TestResult>('POST', `/connections/${id}/test`),
}
