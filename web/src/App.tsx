import type { ReactNode } from 'react'
import { Route, Routes } from 'react-router-dom'
import { useAuth } from './auth/AuthContext'
import Login from './auth/Login'
import Layout from './components/Layout'
import Overview from './pages/Overview'
import Pipelines from './pages/Pipelines'
import PipelineNew from './pages/PipelineNew'
import PipelineDetail from './pages/PipelineDetail'
import PipelineEdit from './pages/PipelineEdit'
import Jobs from './pages/Jobs'
import JobNew from './pages/JobNew'
import JobDetail from './pages/JobDetail'
import JobEdit from './pages/JobEdit'
import JobRun from './pages/JobRun'
import Connections from './pages/Connections'
import ConnectionNew from './pages/ConnectionNew'
import ConnectionEdit from './pages/ConnectionEdit'
import Runs from './pages/Runs'
import Catalog from './pages/Catalog'
import DataFlow from './pages/DataFlow'
import AdminUsers from './pages/AdminUsers'
import AdminRoles from './pages/AdminRoles'
import RoleNew from './pages/RoleNew'
import RoleEdit from './pages/RoleEdit'
import AdminTeams from './pages/AdminTeams'
import TeamNew from './pages/TeamNew'
import TeamEdit from './pages/TeamEdit'
import RequirePermission from './components/RequirePermission'
import type { PermissionNeed } from './auth/permissions'
import AuditLog from './pages/AuditLog'
import Processes from './pages/Processes'
import Alerts from './pages/Alerts'
import ApiKeys from './pages/ApiKeys'
import ApiKeyNew from './pages/ApiKeyNew'
import Organization from './pages/Organization'
import CloudCredentialNew from './pages/CloudCredentialNew'
import CloudCredentialEdit from './pages/CloudCredentialEdit'
import SecretStoreNew from './pages/SecretStoreNew'
import SecretStoreEdit from './pages/SecretStoreEdit'
import NotFound from './pages/NotFound'

// The route table names the permission each page needs, in one place.
const guard = (permission: PermissionNeed, page: ReactNode) => (
  <RequirePermission permission={permission}>{page}</RequirePermission>
)

export default function App() {
  const { user, loading } = useAuth()

  if (loading) return <div className="loading">Loading…</div>
  if (!user)
    return (
      <Routes>
        <Route path="*" element={<Login />} />
      </Routes>
    )

  return (
    <Routes>
      <Route element={<Layout />}>
        <Route path="/" element={<Overview />} />
        <Route path="/pipelines" element={guard('pipelines:view', <Pipelines />)} />
        <Route path="/pipelines/new" element={guard('pipelines:create', <PipelineNew />)} />
        <Route path="/pipelines/:id" element={guard('pipelines:view', <PipelineDetail />)} />
        <Route path="/pipelines/:id/edit" element={guard('pipelines:update', <PipelineEdit />)} />
        <Route path="/jobs" element={guard('jobs:view', <Jobs />)} />
        <Route path="/jobs/new" element={guard('jobs:create', <JobNew />)} />
        <Route path="/jobs/:id" element={guard('jobs:view', <JobDetail />)} />
        <Route path="/jobs/:id/edit" element={guard('jobs:update', <JobEdit />)} />
        <Route path="/jobs/:id/runs/:runId" element={guard('jobs:view', <JobRun />)} />
        <Route path="/connections" element={guard('connections:view', <Connections />)} />
        <Route path="/connections/new" element={guard('connections:create', <ConnectionNew />)} />
        <Route path="/connections/:id/edit" element={guard('connections:update', <ConnectionEdit />)} />
        <Route path="/runs" element={guard('runs:view', <Runs />)} />
        <Route path="/catalog" element={guard({ all: ['connections:use', 'pipelines:view'] }, <Catalog />)} />
        <Route path="/flow" element={guard('pipelines:view', <DataFlow />)} />
        <Route path="/admin/users" element={guard('users:view', <AdminUsers />)} />
        <Route path="/admin/roles" element={guard('roles:view', <AdminRoles />)} />
        <Route path="/admin/roles/new" element={guard('roles:create', <RoleNew />)} />
        <Route path="/admin/roles/:id" element={guard('roles:view', <RoleEdit />)} />
        <Route path="/admin/teams" element={guard('teams:view', <AdminTeams />)} />
        <Route path="/admin/teams/new" element={guard('teams:create', <TeamNew />)} />
        <Route path="/admin/teams/:id" element={guard('teams:view', <TeamEdit />)} />
        <Route path="/admin/audit" element={guard('audit:view', <AuditLog />)} />
        <Route path="/admin/processes" element={guard('processes:view', <Processes />)} />
        <Route path="/admin/alerts" element={guard('alerts:view', <Alerts />)} />
        <Route path="/admin/api-keys" element={guard('api_keys:view', <ApiKeys />)} />
        <Route path="/admin/api-keys/new" element={guard('api_keys:create', <ApiKeyNew />)} />
        <Route
          path="/admin/organization"
          element={guard(
            ['organization:update', 'cloud_credentials:view', 'secret_stores:view'],
            <Organization />,
          )}
        />
        <Route
          path="/admin/organization/cloud-credentials/new"
          element={guard('cloud_credentials:create', <CloudCredentialNew />)}
        />
        <Route
          path="/admin/organization/cloud-credentials/:id"
          element={guard('cloud_credentials:view', <CloudCredentialEdit />)}
        />
        <Route
          path="/admin/organization/secret-stores/new"
          element={guard('secret_stores:create', <SecretStoreNew />)}
        />
        <Route
          path="/admin/organization/secret-stores/:id"
          element={guard('secret_stores:view', <SecretStoreEdit />)}
        />
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  )
}
