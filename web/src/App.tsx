import { Route, Routes } from 'react-router-dom'
import { useAuth } from './auth/AuthContext'
import Login from './auth/Login'
import Layout from './components/Layout'
import Overview from './pages/Overview'
import Pipelines from './pages/Pipelines'
import PipelineNew from './pages/PipelineNew'
import PipelineDetail from './pages/PipelineDetail'
import PipelineEdit from './pages/PipelineEdit'
import Connections from './pages/Connections'
import ConnectionNew from './pages/ConnectionNew'
import ConnectionEdit from './pages/ConnectionEdit'
import Runs from './pages/Runs'
import AdminUsers from './pages/AdminUsers'
import RequireAdmin from './components/RequireAdmin'
import NotFound from './pages/NotFound'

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
        <Route path="/pipelines" element={<Pipelines />} />
        <Route path="/pipelines/new" element={<PipelineNew />} />
        <Route path="/pipelines/:id" element={<PipelineDetail />} />
        <Route path="/pipelines/:id/edit" element={<PipelineEdit />} />
        <Route path="/connections" element={<Connections />} />
        <Route path="/connections/new" element={<ConnectionNew />} />
        <Route path="/connections/:id/edit" element={<ConnectionEdit />} />
        <Route path="/runs" element={<Runs />} />
        <Route
          path="/admin/users"
          element={
            <RequireAdmin>
              <AdminUsers />
            </RequireAdmin>
          }
        />
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  )
}
