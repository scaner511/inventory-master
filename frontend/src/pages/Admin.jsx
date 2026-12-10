import { useCallback, useEffect, useRef, useState } from 'react'
import toast from 'react-hot-toast'
import { changePassword } from '../api/auth.js'
import {
  adminResetPassword,
  approveCalculatorLink,
  connectDriveUrl,
  createCalculatorLink,
  createCalculatorLinksBulk,
  createUser,
  deleteCalculatorLink,
  deleteUser,
  disconnectDrive,
  generateCaptureLink,
  getDriveStatus,
  getLogoUrl,
  getSettings,
  getUsers,
  getTermsAcceptances,
  listBackups,
  listCalculatorLinks,
  listDriveBackups,
  purgeBackups,
  rejectCalculatorLink,
  resetCalculatorDevice,
  restoreBackup,
  restoreFromDrive,
  revokeCalculatorLink,
  runBackup,
  updateCalculatorLink,
  updateCalculatorLinkExpiration,
  setSecurityQuestion,
  testDriveConnection,
  updateSettings,
  updateUser,
  uploadBackupToDrive,
} from '../api/index.js'
import { api, openAuthenticatedUrl } from '../api/client.js'
import { useAuth } from '../context/AuthContext.jsx'
import Modal from '../components/ui/Modal.jsx'
import Table, { EmptyState } from '../components/ui/Table.jsx'
import { Button, Field, Input, Select } from '../components/ui/Form.jsx'

const TABS = [
  { id: 'users', label: '👥 Usuarios' },
  { id: 'company', label: '🏢 Empresa' },
  { id: 'backups', label: '💾 Backups', module: 'inventory' },
  { id: 'terms', label: '⚖️ Términos' },
  { id: 'account', label: '🔑 Mi cuenta' },
  { id: 'calculator', label: '🧮 Calculadora', module: 'calculator' },
]

// Los módulos son del CLIENTE (los habilita el Super Admin), no de cada usuario.

export default function Admin() {
  const { user } = useAuth()

  // Cada pestaña ligada a un módulo solo aparece si el Super Admin habilitó
  // ese módulo para el cliente (los módulos vienen del tenant en el login).
  const visibleTabs = TABS.filter(
    (t) =>
      !t.module ||
      !Array.isArray(user?.modules) ||
      user.modules.includes(t.module),
  )

  // Permite abrir directamente en una pestaña: /admin?tab=backups
  const [tab, setTab] = useState(() => {
    const t = new URLSearchParams(window.location.search).get('tab')
    return visibleTabs.some((x) => x.id === t) ? t : 'users'
  })

  if (user?.role !== 'admin') {
    return (
      <div className="mx-auto mt-20 max-w-md rounded-2xl border border-red-500/30 bg-red-500/5 p-8 text-center">
        <p className="text-4xl">🚫</p>
        <h2 className="mt-3 text-xl font-bold text-red-400">Acceso denegado</h2>
        <p className="mt-2 text-sm text-slate-400">Solo los administradores pueden acceder al panel de control.</p>
      </div>
    )
  }

  const activeTab = visibleTabs.some((t) => t.id === tab) ? tab : 'users'

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-2xl font-bold text-white md:text-3xl">Panel de control administrativo</h2>
        <p className="text-sm text-slate-400">Gestión de usuarios de tu empresa y de tu cuenta</p>
      </div>

      <div className="flex flex-wrap gap-2">
        {visibleTabs.map((t) => (
          <button
            key={t.id}
            onClick={() => setTab(t.id)}
            className={`rounded-lg px-4 py-2 text-sm font-semibold transition ${
              activeTab === t.id ? 'bg-blue-600 text-white' : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {activeTab === 'users' && <UsersTab />}
      {activeTab === 'company' && <CompanyTab />}
      {activeTab === 'backups' && <BackupsTab />}
      {activeTab === 'terms' && <TermsTab />}
      {activeTab === 'account' && <AccountTab />}
      {activeTab === 'calculator' && <CalculatorTab />}
    </div>
  )
}

/* ================= USUARIOS ================= */

const MAX_USERS = 4

function UsersTab() {
  const [users, setUsers] = useState([])
  const [createOpen, setCreateOpen] = useState(false)
  const [form, setForm] = useState({ username: '', seller_name: '', role: 'user', security_question: '', security_answer: '' })
  const [saving, setSaving] = useState(false)
  const [resetTarget, setResetTarget] = useState(null)
  const [resetPass, setResetPass] = useState('')

  const load = useCallback(async () => {
    try {
      setUsers(await getUsers())
    } catch {
      /* interceptor */
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  async function handleCreate(e) {
    e.preventDefault()
    if (form.username.length < 3) {
      return toast.error('El usuario debe tener al menos 3 caracteres')
    }
    setSaving(true)
    try {
      await createUser(form)
      toast.success('Usuario creado')
      setCreateOpen(false)
      setForm({ username: '', seller_name: '', role: 'user', security_question: '', security_answer: '' })
      load()
    } catch {
      /* interceptor */
    } finally {
      setSaving(false)
    }
  }

  async function handleDelete(u) {
    if (!window.confirm(`¿Eliminar al usuario "${u.username}"?`)) return
    try {
      await deleteUser(u.id)
      toast.success('Usuario eliminado')
      load()
    } catch {
      /* interceptor */
    }
  }

  async function handleReset(e) {
    e.preventDefault()
    if (!resetTarget) return
    setSaving(true)
    try {
      await adminResetPassword(resetTarget.id, resetPass)
      toast.success(`Contraseña de ${resetTarget.username} actualizada`)
      setResetTarget(null)
      setResetPass('')
    } catch {
      /* interceptor */
    } finally {
      setSaving(false)
    }
  }

  async function handleCaptureLink(u) {
    try {
      const { capture_token } = await generateCaptureLink(u.id)
      const url = `${window.location.origin}/captacion/tablet?token=${capture_token}`
      try {
        await navigator.clipboard.writeText(url)
        toast.success(`Enlace de captación de ${u.username} copiado`)
      } catch {
        window.prompt(`Enlace de captación de ${u.username}`, url)
      }
      load()
    } catch {
      /* interceptor */
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-slate-400">
          Usuarios de tu empresa: <span className="font-bold text-slate-200">{users.length}/{MAX_USERS}</span>
        </p>
        {users.length < MAX_USERS && <Button onClick={() => setCreateOpen(true)}>➕ Crear usuario</Button>}
      </div>

      {users.length === 0 ? (
        <EmptyState message="No hay usuarios" />
      ) : (
        <Table
          columns={[
            { key: 'username', label: 'Usuario' },
            { key: 'role', label: 'Rol', align: 'center' },
            { key: 'active', label: 'Activo', align: 'center' },
            { key: 'mustChange', label: 'Contraseña', align: 'center' },
            { key: 'created', label: 'Creado' },
            { key: 'actions', label: 'Acciones', align: 'center' },
          ]}
        >
          {users.map((u) => (
            <tr key={u.id} className="transition hover:bg-slate-800/40">
              <td className="px-4 py-3 font-medium text-slate-100">
                {u.username}
                {u.seller_name && (
                  <span className="block text-xs font-normal text-slate-500">{u.seller_name}</span>
                )}
              </td>
              <td className="px-4 py-3 text-center">
                <span className={`rounded-full px-2.5 py-0.5 text-xs font-bold ${u.role === 'admin' ? 'bg-blue-500/10 text-blue-400' : u.role === 'superadmin' ? 'bg-purple-500/10 text-purple-400' : 'bg-slate-500/10 text-slate-400'}`}>
                  {u.role === 'admin' ? 'Administrador' : u.role === 'superadmin' ? 'Super Admin' : 'Operador'}
                </span>
              </td>
              <td className="px-4 py-3 text-center">
                <span className={`text-sm ${u.is_active ? 'text-emerald-400' : 'text-red-400'}`}>{u.is_active ? '✓' : '✗'}</span>
              </td>
              <td className="px-4 py-3 text-center">
                {u.must_change_password ? (
                  <span className="rounded-full bg-amber-500/10 px-2.5 py-0.5 text-xs font-bold text-amber-400" title="Debe cambiarla en su primer acceso">
                    Cambio pendiente
                  </span>
                ) : (
                  <span className="rounded-full bg-emerald-500/10 px-2.5 py-0.5 text-xs font-bold text-emerald-400">✓ Actualizada</span>
                )}
              </td>
              <td className="px-4 py-3 text-xs text-slate-400">{new Date(u.created_at).toLocaleDateString()}</td>
              <td className="px-4 py-3 text-center">
                <div className="flex justify-center gap-1">
                  <button
                    onClick={() => handleCaptureLink(u)}
                    className="rounded-lg bg-emerald-500/10 p-2 text-emerald-400 transition hover:bg-emerald-500/20"
                    title="Copiar enlace fijo de captación"
                  >
                    🔗
                  </button>
                  <button
                    onClick={() => {
                      setResetTarget(u)
                      setResetPass('')
                    }}
                    className="rounded-lg bg-amber-500/10 p-2 text-amber-400 transition hover:bg-amber-500/20"
                    title="Restablecer contraseña"
                  >
                    🔑
                  </button>
                  {u.username !== 'admin' && (
                    <button
                      onClick={() => handleDelete(u)}
                      className="rounded-lg bg-red-500/10 p-2 text-red-400 transition hover:bg-red-500/20"
                      title="Eliminar"
                    >
                      🗑️
                    </button>
                  )}
                </div>
              </td>
            </tr>
          ))}
        </Table>
      )}

      <Modal open={createOpen} onClose={() => setCreateOpen(false)} title="Crear nuevo usuario" wide>
        <form onSubmit={handleCreate} className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <Field label="Nombre de usuario">
            <Input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} required />
          </Field>
          <Field label="Nombre del vendedor" hint="Se muestra en el Reporte Mensual (opcional)">
            <Input value={form.seller_name} onChange={(e) => setForm({ ...form, seller_name: e.target.value })} maxLength={120} placeholder="Ej: Juan Pérez" />
          </Field>
          <div className="rounded-lg border border-blue-500/20 bg-blue-500/5 p-3 text-xs text-slate-300">
            🔑 La contraseña inicial será <span className="font-mono font-bold text-blue-300">Cambiar123!</span>
            <br />
            El usuario deberá cambiarla en su primer inicio de sesión.
          </div>
          <Field label="Rol">
            <Select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>
              <option value="user">Operador (usuario normal)</option>
              <option value="admin">Administrador</option>
            </Select>
          </Field>
          <div className="hidden sm:block" />
          <Field label="Pregunta de seguridad" hint="Para recuperación de contraseña (opcional)">
            <Input value={form.security_question} onChange={(e) => setForm({ ...form, security_question: e.target.value })} placeholder="Ej: ¿Nombre de tu primera mascota?" />
          </Field>
          <Field label="Respuesta de seguridad">
            <Input value={form.security_answer} onChange={(e) => setForm({ ...form, security_answer: e.target.value })} />
          </Field>
          <div className="flex justify-end gap-2 sm:col-span-2">
            <Button type="button" variant="ghost" onClick={() => setCreateOpen(false)}>
              Cancelar
            </Button>
            <Button type="submit" variant="success" disabled={saving}>
              {saving ? 'Guardando...' : 'Guardar usuario'}
            </Button>
          </div>
        </form>
      </Modal>

      <Modal open={Boolean(resetTarget)} onClose={() => setResetTarget(null)} title="Restablecer contraseña">
        <form onSubmit={handleReset} className="space-y-4">
          <p className="text-sm text-slate-300">
            Nueva contraseña para <span className="font-bold">{resetTarget?.username}</span>
          </p>
          <Field label="Nueva contraseña">
            <Input type="text" value={resetPass} onChange={(e) => setResetPass(e.target.value)} placeholder="Mínimo 6 caracteres" required />
          </Field>
          <p className="text-xs text-slate-500">El usuario deberá volver a cambiarla en su próximo inicio de sesión.</p>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setResetTarget(null)}>
              Cancelar
            </Button>
            <Button type="submit" variant="warning" disabled={saving}>
              Guardar
            </Button>
          </div>
        </form>
      </Modal>
    </div>
  )
}

/* ================= EMPRESA ================= */

export function CompanyTab() {
  const { user } = useAuth()
  const hasInventory =
    user?.role === 'superadmin' ||
    !Array.isArray(user?.modules) ||
    user.modules.includes('inventory')
  const [settings, setSettings] = useState(null)
  const [name, setName] = useState('')
  const [threshold, setThreshold] = useState(5)
  const [w1, setW1] = useState('Almacén Principal')
  const [w2, setW2] = useState('Vehículo')
  const [w3, setW3] = useState('Almacén Secundario')
  const [itbisRate, setItbisRate] = useState('18')
  const [currency, setCurrency] = useState('DOP')
  const [aiProvider, setAiProvider] = useState('anthropic')
  const [aiKey, setAiKey] = useState('')
  const [aiModel, setAiModel] = useState('')
  const [aiKeySet, setAiKeySet] = useState(false)
  const [saving, setSaving] = useState(false)
  const [logoBlobUrl, setLogoBlobUrl] = useState(null)
  const fileRef = useRef(null)

  async function loadSettings() {
    try {
      const s = await getSettings()
      setSettings(s)
      setName(s.company_name || '')
      setThreshold(s.low_stock_threshold)
      setW1(s.warehouse1_name || 'Almacén Principal')
      setW2(s.warehouse2_name || 'Vehículo')
      setW3(s.warehouse3_name || 'Almacén Secundario')
      setItbisRate(String(s.itbis_rate ?? 18))
      setCurrency(s.currency || 'DOP')
      setAiProvider(s.assistant_provider || (s.anthropic_api_key_set ? 'anthropic' : 'anthropic'))
      setAiModel(s.assistant_model || s.anthropic_model || '')
      setAiKeySet(!!s.assistant_api_key_set || !!s.anthropic_api_key_set)
      setAiKey('')
      if (s.has_logo) {
        const url = await getLogoUrl()
        setLogoBlobUrl(url)
      }
    } catch {}
  }

  useEffect(() => {
    loadSettings()
  }, [])

  async function handleSave() {
    setSaving(true)
    try {
      await updateSettings({
        company_name: name,
        low_stock_threshold: Number(threshold),
        warehouse1_name: w1,
        warehouse2_name: w2,
        warehouse3_name: w3,
        itbis_rate: Number(itbisRate),
        currency,
        assistant_provider: aiProvider,
        assistant_model: aiModel || null,
        ...(aiKey.trim() ? { assistant_api_key: aiKey.trim() } : {}),
      })
      toast.success('Configuración guardada')
      loadSettings()
    } catch {
      /* interceptor */
    } finally {
      setSaving(false)
    }
  }

  async function handleLogo(e) {
    const file = e.target.files?.[0]
    if (!file) return
    const fd = new FormData()
    fd.append('file', file)
    try {
      const { data } = await api.post('/settings/logo', fd)
      toast.success(data.message)
      setSettings({ ...settings, has_logo: true })
      setLogoBlobUrl(await getLogoUrl())
      window.dispatchEvent(new Event('company-logo-updated'))
    } catch {
      /* interceptor */
    } finally {
      e.target.value = ''
    }
  }

  return (
    <div className="grid max-w-3xl grid-cols-1 gap-6 md:grid-cols-2">
      <div className="space-y-4 rounded-2xl border border-slate-800 bg-slate-900 p-6">
        <h3 className="font-bold text-slate-100">Datos de la empresa</h3>
        <Field label="Nombre de la empresa" hint="Se usa en los comprobantes PDF">
          <Input value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        {hasInventory && (
          <>
            <Field label="Umbral de stock bajo" hint="Productos con stock igual o menor a este valor se alertan">
              <Input type="number" min="1" value={threshold} onChange={(e) => setThreshold(e.target.value)} />
            </Field>
            <h4 className="pt-2 font-semibold text-slate-200">Nombres de almacenes (3 slots fijos)</h4>
            <Field label="Almacén 1 (slot 1)">
              <Input value={w1} onChange={(e) => setW1(e.target.value)} />
            </Field>
            <Field label="Almacén 2 (slot 2)">
              <Input value={w2} onChange={(e) => setW2(e.target.value)} />
            </Field>
            <Field label="Almacén 3 (slot 3)">
              <Input value={w3} onChange={(e) => setW3(e.target.value)} />
            </Field>
          </>
        )}
        <h4 className="pt-2 font-semibold text-slate-200">Calculadora de cotizaciones</h4>
        <Field label="ITBIS (%)" hint="Impuesto aplicado en las cotizaciones">
          <Input type="number" min="0" max="100" step="0.01" value={itbisRate} onChange={(e) => setItbisRate(e.target.value)} />
        </Field>
        <Field label="Moneda" hint="Código ISO de 3 letras para los montos">
          <Select value={currency} onChange={(e) => setCurrency(e.target.value)}>
            <option value="DOP">DOP — Peso dominicano (RD$)</option>
            <option value="USD">USD — Dólar (US$)</option>
            <option value="EUR">EUR — Euro (€)</option>
            <option value="MXN">MXN — Peso mexicano ($)</option>
          </Select>
        </Field>
        <h4 className="pt-2 font-semibold text-slate-200">Asistente IA</h4>
        <Field label="Proveedor" hint="Con qué IA responde el asistente del menú lateral.">
          <Select value={aiProvider} onChange={(e) => { setAiProvider(e.target.value); setAiModel('') }}>
            <option value="anthropic">Claude (Anthropic)</option>
            <option value="openai">ChatGPT (OpenAI)</option>
            <option value="gemini">Gemini (Google)</option>
          </Select>
        </Field>
        <Field
          label={
            aiProvider === 'openai'
              ? 'API key de OpenAI'
              : aiProvider === 'gemini'
                ? 'API key de Google Gemini'
                : 'API key de Anthropic'
          }
          hint={
            aiKeySet
              ? 'Ya hay una clave guardada. Escribe una nueva para reemplazarla o usa "Quitar clave".'
              : aiProvider === 'openai'
                ? 'Créala en platform.openai.com → API keys.'
                : aiProvider === 'gemini'
                  ? 'Créala en aistudio.google.com/apikey.'
                  : 'Créala en console.anthropic.com → API Keys.'
          }
        >
          <Input
            type="password"
            value={aiKey}
            onChange={(e) => setAiKey(e.target.value)}
            placeholder={aiKeySet ? '•••••••• (guardada)' : aiProvider === 'openai' ? 'sk-...' : aiProvider === 'gemini' ? 'AIza...' : 'sk-ant-...'}
            autoComplete="new-password"
          />
        </Field>
        <Field label="Modelo" hint="Déjalo vacío para usar el predeterminado del proveedor.">
          <Select value={aiModel} onChange={(e) => setAiModel(e.target.value)}>
            <option value="">Predeterminado</option>
            {aiProvider === 'anthropic' && (
              <>
                <option value="claude-sonnet-4-5-20250929">Claude Sonnet 4.5</option>
                <option value="claude-haiku-4-5-20251001">Claude Haiku 4.5</option>
              </>
            )}
            {aiProvider === 'openai' && (
              <>
                <option value="gpt-4o-mini">GPT-4o mini</option>
                <option value="gpt-4o">GPT-4o</option>
              </>
            )}
            {aiProvider === 'gemini' && (
              <>
                <option value="gemini-3.8-flash">Gemini 3.8 Flash (recomendado)</option>
                <option value="gemini-3-flash-preview">Gemini 3 Flash</option>
                <option value="gemini-3.1-pro-preview">Gemini 3.1 Pro</option>
              </>
            )}
          </Select>
        </Field>
        {aiKeySet && (
          <button
            type="button"
            onClick={async () => {
              try {
                await updateSettings({ assistant_api_key: '', anthropic_api_key: '', assistant_provider: aiProvider })
                toast.success('Clave del asistente eliminada')
                loadSettings()
              } catch { /* interceptor */ }
            }}
            className="text-xs text-red-400 underline hover:text-red-300"
          >
            Quitar clave guardada
          </button>
        )}
        <Button onClick={handleSave} disabled={saving}>
          {saving ? 'Guardando...' : 'Guardar cambios'}
        </Button>
      </div>

      <div className="space-y-4 rounded-2xl border border-slate-800 bg-slate-900 p-6">
        <h3 className="font-bold text-slate-100">Logo de empresa</h3>
        {settings?.has_logo && logoBlobUrl ? (
          <img src={logoBlobUrl} alt="Logo" className="max-h-32 rounded-lg border border-slate-700 bg-white object-contain p-2" />
        ) : (
          <p className="text-sm text-slate-500">Aún no hay logo configurado. Se usará el título genérico en los PDFs.</p>
        )}
        <input ref={fileRef} type="file" accept=".png,.jpg,.jpeg,.bmp,.webp" className="hidden" onChange={handleLogo} />
        <Button variant="ghost" onClick={() => fileRef.current?.click()}>
          {settings?.has_logo ? '🔄 Cambiar logo' : '🖼️ Subir logo'}
        </Button>
      </div>
    </div>
  )
}

/* ================= BACKUPS ================= */

export function BackupsTab() {
  const { user } = useAuth()
  const isSuper = user?.role === 'superadmin'
  const [backups, setBackups] = useState([])
  const [running, setRunning] = useState(false)
  const [busy, setBusy] = useState(false)
  const [drive, setDrive] = useState(null)
  const [testing, setTesting] = useState(false)
  const [uploadingName, setUploadingName] = useState(null)
  const [driveFiles, setDriveFiles] = useState(null)
  const [driveBusyId, setDriveBusyId] = useState(null)
  const restoreRef = useRef(null)

  const load = useCallback(async () => {
    if (isSuper) {
      try {
        setBackups(await listBackups())
      } catch {
        /* interceptor */
      }
    } else {
      setBackups([])
    }
    try {
      setDrive(await getDriveStatus())
    } catch {
      setDrive({ configured: false, mode: null, folder_id: null, auto_upload: false, oauth_available: false })
    }
  }, [isSuper])

  useEffect(() => {
    load()
  }, [load])

  // Copias guardadas en Google Drive (solo si hay conexión configurada)
  const loadDriveFiles = useCallback(async () => {
    try {
      const res = await listDriveBackups()
      setDriveFiles(res.files || [])
    } catch {
      /* interceptor */
      setDriveFiles([])
    }
  }, [])

  useEffect(() => {
    if (drive?.configured) loadDriveFiles()
  }, [drive?.configured, loadDriveFiles])

  // Resultado del flujo "Conectar con Google Drive" (?drive=ok | drive=error:...)
  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const flag = params.get('drive')
    if (!flag) return
    if (flag === 'ok') toast.success('Google Drive conectado correctamente')
    else if (flag.startsWith('error:')) toast.error(`No se pudo conectar Drive: ${decodeURIComponent(flag.slice(6))}`)
    params.delete('drive')
    const qs = params.toString()
    window.history.replaceState({}, '', window.location.pathname + (qs ? `?${qs}` : ''))
  }, [])

  async function handleRun() {
    setRunning(true)
    try {
      const res = await runBackup()
      let msg = `${res.message} (${res.kind})`
      if (res.drive?.uploaded) msg += ' · subido a Drive ✓'
      if (res.drive && res.drive.uploaded === false) toast.error(`No se pudo subir a Drive: ${res.drive.error}`)
      toast.success(msg)
      load()
    } catch {
      /* interceptor */
    } finally {
      setRunning(false)
    }
  }

  async function handleTestDrive() {
    setTesting(true)
    try {
      const res = await testDriveConnection()
      toast.success(res.message)
    } catch {
      /* interceptor */
    } finally {
      setTesting(false)
    }
  }

  async function handleDisconnectDrive() {
    if (!window.confirm('Se desconectará Google Drive. Los backups seguirán creándose localmente. ¿Continuar?')) return
    setBusy(true)
    try {
      const res = await disconnectDrive()
      toast.success(res.message)
      load()
    } catch {
      /* interceptor */
    } finally {
      setBusy(false)
    }
  }

  async function handleUploadToDrive(name) {
    setUploadingName(name)
    try {
      const res = await uploadBackupToDrive(name)
      toast.success(res.message)
      loadDriveFiles()
    } catch {
      /* interceptor */
    } finally {
      setUploadingName(null)
    }
  }

  async function handleRestoreFromDrive(f) {
    if (!window.confirm(`Esto REEMPLAZARÁ todos los datos actuales con la copia "${f.name}" de Google Drive. ¿Continuar?`)) return
    setDriveBusyId(f.id)
    try {
      const res = await restoreFromDrive(f.id)
      toast.success(res.message)
      load()
      loadDriveFiles()
    } catch {
      /* interceptor */
    } finally {
      setDriveBusyId(null)
    }
  }

  async function handlePurge() {
    if (!window.confirm('Se eliminarán TODOS los backups excepto el más reciente. ¿Continuar?')) return
    setBusy(true)
    try {
      const res = await purgeBackups()
      toast.success(res.message)
      load()
    } catch {
      /* interceptor */
    } finally {
      setBusy(false)
    }
  }

  async function handleRestore(e) {
    const file = e.target.files?.[0]
    if (!file) return
    if (!window.confirm('Esto REEMPLAZARÁ todos los datos actuales (productos, préstamos, usuarios, historial) con los del respaldo. ¿Continuar?')) {
      e.target.value = ''
      return
    }
    setBusy(true)
    try {
      const res = await restoreBackup(file)
      toast.success(res.message)
      load()
    } catch {
      /* interceptor */
    } finally {
      setBusy(false)
      e.target.value = ''
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-800 bg-slate-900 p-6">
        <div>
          <h3 className="font-bold text-slate-100">Backups automáticos</h3>
          <p className="text-sm text-slate-400">
            {isSuper
              ? 'Se genera un respaldo diario a las 03:00 con retención de 30 días. La copia se crea con pg_dump (o Excel si pg_dump no está disponible).'
              : 'Respalda los datos de tu empresa (solo los tuyos) y guárdalos en tu propio Google Drive.'}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {isSuper && (
            <>
              <input ref={restoreRef} type="file" accept=".xlsx" className="hidden" onChange={handleRestore} />
              <Button variant="ghost" onClick={() => restoreRef.current?.click()} disabled={busy}>
                📂 Cargar base de datos anterior
              </Button>
              <Button variant="warning" onClick={handlePurge} disabled={busy}>
                🧹 Borrar todas menos la última
              </Button>
            </>
          )}
          <Button variant="success" onClick={handleRun} disabled={running || busy}>
            {running ? 'Generando...' : '💾 Hacer backup ahora'}
          </Button>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-800 bg-slate-900 p-6">
        <div>
          <h3 className="font-bold text-slate-100">
            Google Drive{' '}
            {drive?.mode === 'oauth' && (
              <span className="ml-1 rounded-full bg-emerald-500/10 px-2 py-0.5 text-xs font-semibold text-emerald-400">Conectado</span>
            )}
            {drive?.mode === 'service_account' && (
              <span className="ml-1 rounded-full bg-emerald-500/10 px-2 py-0.5 text-xs font-semibold text-emerald-400">Conectado (cuenta de servicio)</span>
            )}
            {!drive?.configured && (
              <span className="ml-1 rounded-full bg-slate-500/10 px-2 py-0.5 text-xs font-semibold text-slate-400">No conectado</span>
            )}
            {drive?.auto_upload && (
              <span className="ml-1 rounded-full bg-blue-500/10 px-2 py-0.5 text-xs font-semibold text-blue-400">Auto-subida activada</span>
            )}
          </h3>
          {drive?.mode === 'oauth' ? (
            <p className="text-sm text-slate-400">
              Conectado a la cuenta <span className="text-slate-200">{drive.email}</span>
              {drive.folder_name && (
                <> · carpeta <span className="font-mono text-xs text-slate-300">{drive.folder_name}</span></>
              )}. Usa ⬆️ para subir cualquier copia manualmente.
            </p>
          ) : drive?.mode === 'service_account' ? (
            <p className="text-sm text-slate-400">
              Carpeta destino: <span className="font-mono text-xs text-slate-300">{drive.folder_id}</span> (cuenta de servicio).
            </p>
          ) : drive?.oauth_available ? (
            <p className="text-sm text-slate-400">
              Guarda tus backups automáticamente en tu propio Google Drive. Autoriza el acceso con tu cuenta y listo.
            </p>
          ) : (
            <p className="text-sm text-slate-400">
              Para usar Drive configura en el servidor GOOGLE_OAUTH_CLIENT_ID/SECRET (botón Conectar) o las variables de cuenta de servicio (ver .env.example).
            </p>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          {!drive?.configured && drive?.oauth_available && (
            <Button variant="success" onClick={() => { window.location.href = connectDriveUrl() }}>
              🔗 Conectar con Google Drive
            </Button>
          )}
          {drive?.configured && (
            <Button variant="ghost" onClick={handleTestDrive} disabled={testing}>
              {testing ? 'Probando...' : '🔌 Probar conexión'}
            </Button>
          )}
          {drive?.mode === 'oauth' && (
            <Button variant="warning" onClick={handleDisconnectDrive} disabled={busy}>
              Desconectar
            </Button>
          )}
        </div>
      </div>

      {isSuper && backups.length === 0 && <EmptyState message="Aún no hay backups" />}

      {isSuper && backups.length > 0 && (
        <Table
          columns={[
            { key: 'name', label: 'Archivo' },
            { key: 'size', label: 'Tamaño', align: 'center' },
            { key: 'created', label: 'Creado' },
            { key: 'download', label: '', align: 'center' },
          ]}
        >
          {backups.map((b) => (
            <tr key={b.name} className="transition hover:bg-slate-800/40">
              <td className="px-4 py-3 font-mono text-xs text-slate-200">{b.name}</td>
              <td className="px-4 py-3 text-center text-slate-300">{b.size_kb} KB</td>
              <td className="px-4 py-3 text-xs text-slate-400">{new Date(b.created).toLocaleString('es-US')}</td>
              <td className="px-4 py-3 text-center">
                <div className="flex items-center justify-center gap-1">
                  {drive?.configured && (
                    <button
                      onClick={() => handleUploadToDrive(b.name)}
                      disabled={uploadingName === b.name}
                      className="rounded-lg bg-emerald-500/10 p-2 text-emerald-400 transition hover:bg-emerald-500/20 disabled:opacity-50"
                      title={uploadingName === b.name ? 'Subiendo...' : 'Subir a Google Drive'}
                    >
                      ⬆️
                    </button>
                  )}
                  <button
                    onClick={() => openAuthenticatedUrl(b.url)}
                    className="rounded-lg bg-blue-500/10 p-2 text-blue-400 transition hover:bg-blue-500/20"
                    title="Descargar"
                  >
                    ⬇️
                  </button>
                </div>
              </td>
            </tr>
          ))}
        </Table>
      )}

      {drive?.configured && (
        <div className="rounded-xl border border-slate-700 bg-slate-800/50 p-4">
          <div className="flex items-center justify-between gap-2 mb-3">
            <h3 className="text-sm font-semibold text-slate-200">
              ☁️ En Google Drive{' '}
              {drive.mode === 'oauth' ? (
                <span className="font-normal text-slate-400">· cuenta {drive.email}</span>
              ) : (
                <span className="font-normal text-slate-400">· carpeta compartida</span>
              )}
            </h3>
            <Button variant="ghost" onClick={loadDriveFiles}>
              🔄 Actualizar
            </Button>
          </div>
          {!driveFiles ? (
            <p className="text-sm text-slate-400">Cargando copias de Drive...</p>
          ) : driveFiles.length === 0 ? (
            <EmptyState message="Todavía no hay copias en Drive" />
          ) : (
            <Table
              columns={[
                { key: 'name', label: 'Archivo' },
                { key: 'size', label: 'Tamaño', align: 'center' },
                { key: 'modified', label: 'Subido' },
                { key: 'actions', label: '', align: 'center' },
              ]}
            >
              {driveFiles.map((f) => (
                <tr key={f.id} className="transition hover:bg-slate-800/40">
                  <td className="px-4 py-3 font-mono text-xs text-slate-200">{f.name}</td>
                  <td className="px-4 py-3 text-center text-slate-300">{f.size_kb ?? '?'} KB</td>
                  <td className="px-4 py-3 text-xs text-slate-400">
                    {f.modified ? new Date(f.modified).toLocaleString('es-US') : '-'}
                  </td>
                  <td className="px-4 py-3 text-center">
                    <div className="flex items-center justify-center gap-1">
                      <button
                        onClick={() => openAuthenticatedUrl(`/backup/drive/download/${f.id}`)}
                        className="rounded-lg bg-blue-500/10 p-2 text-blue-400 transition hover:bg-blue-500/20"
                        title="Descargar a este equipo"
                      >
                        ⬇️
                      </button>
                      {isSuper && f.kind === 'excel' && (
                        <button
                          onClick={() => handleRestoreFromDrive(f)}
                          disabled={driveBusyId === f.id}
                          className="rounded-lg bg-amber-500/10 p-2 text-amber-400 transition hover:bg-amber-500/20 disabled:opacity-50"
                          title={driveBusyId === f.id ? 'Restaurando...' : 'Restaurar esta copia'}
                        >
                          ♻️
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </Table>
          )}
          <p className="mt-3 text-xs text-slate-500">
            ⬇️ descarga el respaldo a tu equipo{isSuper ? ' · ♻️ restaura los datos directamente desde Drive (reemplaza todo lo actual)' : ''}
          </p>
        </div>
      )}
    </div>
  )
}

/* ================= TÉRMINOS Y CONDICIONES ================= */

export function TermsTab() {
  const [rows, setRows] = useState([])

  const load = useCallback(async () => {
    try {
      setRows(await getTermsAcceptances())
    } catch {
      /* interceptor */
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const acceptedCount = rows.filter((r) => r.accepted_terms).length

  return (
    <div className="space-y-4">
      <p className="text-sm text-slate-400">
        Registro de aceptación de los Términos y Condiciones de Uso y la Política de Privacidad por parte de los usuarios
        de tu empresa.{' '}
        <span className="font-bold text-slate-200">
          {acceptedCount} de {rows.length}
        </span>{' '}
        han aceptado.
      </p>
      {rows.length === 0 ? (
        <EmptyState message="No hay usuarios en tu empresa" />
      ) : (
        <Table
          columns={[
            { key: 'username', label: 'Usuario' },
            { key: 'role', label: 'Rol', align: 'center' },
            { key: 'accepted', label: 'Aceptación', align: 'center' },
            { key: 'date', label: 'Fecha y hora de aceptación' },
          ]}
        >
          {rows.map((r) => (
            <tr key={r.id} className="transition hover:bg-slate-800/40">
              <td className="px-4 py-3 font-medium text-slate-100">{r.username}</td>
              <td className="px-4 py-3 text-center text-sm text-slate-300">
                {r.role === 'admin' ? 'Administrador' : r.role === 'superadmin' ? 'Super Admin' : 'Operador'}
              </td>
              <td className="px-4 py-3 text-center">
                {r.accepted_terms ? (
                  <span className="rounded-full bg-emerald-500/10 px-2.5 py-0.5 text-xs font-bold text-emerald-400">✓ Aceptado</span>
                ) : (
                  <span className="rounded-full bg-red-500/10 px-2.5 py-0.5 text-xs font-bold text-red-400">Pendiente</span>
                )}
              </td>
              <td className="px-4 py-3 text-xs text-slate-400">
                {r.accepted_terms_date ? new Date(r.accepted_terms_date).toLocaleString('es-US') : '—'}
              </td>
            </tr>
          ))}
        </Table>
      )}
    </div>
  )
}

/* ================= MI CUENTA ================= */

export function AccountTab() {
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [question, setQuestion] = useState('')
  const [answer, setAnswer] = useState('')

  async function handlePass(e) {
    e.preventDefault()
    if (next.length < 6) return toast.error('La nueva contraseña debe tener al menos 6 caracteres')
    try {
      await changePassword(current, next)
      toast.success('Contraseña actualizada')
      setCurrent('')
      setNext('')
    } catch {
      /* interceptor */
    }
  }

  async function handleQuestion(e) {
    e.preventDefault()
    if (!question.trim() || !answer.trim()) return toast.error('Completa pregunta y respuesta')
    try {
      await setSecurityQuestion(question.trim(), answer.trim())
      toast.success('Pregunta de seguridad guardada')
      setQuestion('')
      setAnswer('')
    } catch {
      /* interceptor */
    }
  }

  return (
    <div className="grid max-w-3xl grid-cols-1 gap-6 md:grid-cols-2">
      <form onSubmit={handlePass} className="space-y-4 rounded-2xl border border-slate-800 bg-slate-900 p-6">
        <h3 className="font-bold text-slate-100">Cambiar mi contraseña</h3>
        <Field label="Contraseña actual">
          <Input type="password" value={current} onChange={(e) => setCurrent(e.target.value)} required />
        </Field>
        <Field label="Nueva contraseña">
          <Input type="password" value={next} onChange={(e) => setNext(e.target.value)} required />
        </Field>
        <Button type="submit">Actualizar contraseña</Button>
      </form>

      <form onSubmit={handleQuestion} className="space-y-4 rounded-2xl border border-slate-800 bg-slate-900 p-6">
        <h3 className="font-bold text-slate-100">Pregunta de seguridad</h3>
        <p className="text-xs text-slate-500">Se usa para recuperar tu contraseña si la olvidas.</p>
        <Field label="Pregunta">
          <Input value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="Ej: ¿Nombre de tu primera mascota?" />
        </Field>
        <Field label="Respuesta">
          <Input value={answer} onChange={(e) => setAnswer(e.target.value)} />
        </Field>
        <Button type="submit" variant="success">
          Guardar pregunta
        </Button>
      </form>
    </div>
  )
}

/* ================= CALCULADORA ================= */

const CALCULATOR_LINK_STATUS = {
  available: { label: 'Disponible', className: 'bg-slate-500/10 text-slate-300' },
  pending: { label: 'Pendiente', className: 'bg-amber-500/10 text-amber-300' },
  active: { label: 'Activo', className: 'bg-emerald-500/10 text-emerald-300' },
  revoked: { label: 'Revocado', className: 'bg-red-500/10 text-red-300' },
}

function calculatorUrlFor(link) {
  return `${window.location.origin}/calculator/public/${link.token}`
}

function formatCalculatorDate(value) {
  if (!value) return ''
  return new Date(value).toLocaleString()
}

const CALCULATOR_EXPIRY_OPTIONS = [
  { value: '', label: 'No expira (hasta revocar)' },
  { value: '1', label: '1 día' },
  { value: '7', label: '7 días' },
  { value: '15', label: '15 días' },
  { value: '30', label: '30 días' },
  { value: '60', label: '60 días' },
  { value: '90', label: '90 días' },
  { value: '180', label: '180 días' },
  { value: '365', label: '365 días' },
]

function isLinkExpired(link) {
  return !!link?.expires_at && new Date(link.expires_at).getTime() <= Date.now()
}

function linkExpiryText(link) {
  if (!link?.expires_at) return 'Este enlace no expira hasta que lo revoques.'
  const ms = new Date(link.expires_at).getTime() - Date.now()
  const days = Math.ceil(ms / 86400000)
  if (days < 0) return `Venció hace ${Math.abs(days)} día${Math.abs(days) === 1 ? '' : 's'} — el acceso ya está cortado.`
  if (days === 0) return 'Vence hoy — el acceso se cortará al final del día.'
  return `Vence en ${days} día${days === 1 ? '' : 's'} (${formatCalculatorDate(link.expires_at)}).`
}

function initialExpiryValue(link) {
  if (!link?.expires_at || isLinkExpired(link)) return ''
  const daysLeft = Math.ceil((new Date(link.expires_at) - Date.now()) / 86400000)
  return daysLeft >= 1 && daysLeft <= 365 ? String(daysLeft) : ''
}

function LinkSellerEditor({ link, onSaved }) {
  const [value, setValue] = useState(link.seller_name || '')
  const [saving, setSaving] = useState(false)

  async function save() {
    setSaving(true)
    try {
      await updateCalculatorLink(link.id, { seller_name: value.trim() })
      toast.success('Nombre del vendedor guardado')
      onSaved()
    } catch {
      /* el interceptor muestra el error */
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <Input
        value={value}
        onChange={(e) => setValue(e.target.value)}
        placeholder="Nombre del vendedor (ej: Juan Pérez)"
        maxLength={120}
        className="!w-64 px-2 py-1 text-xs"
        disabled={saving}
      />
      <Button type="button" variant="ghost" className="!px-3 !py-1 text-xs" onClick={save} disabled={saving}>
        {saving ? 'Guardando…' : 'Guardar nombre'}
      </Button>
      <span className="text-xs text-slate-500">
        {link.seller_name
          ? `En el reporte aparece como "${link.seller_name}"`
          : 'Sin nombre: el reporte usa la etiqueta del enlace.'}
      </span>
    </div>
  )
}

function LinkExpirationEditor({ link, onSaved }) {
  const [value, setValue] = useState(() => initialExpiryValue(link))
  const [saving, setSaving] = useState(false)

  async function save() {
    setSaving(true)
    try {
      await updateCalculatorLinkExpiration(link.id, value === '' ? null : Number(value))
      toast.success('Vigencia actualizada')
      onSaved()
    } catch {
      /* el interceptor muestra el error */
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className={`text-xs ${isLinkExpired(link) ? 'font-semibold text-red-400' : 'text-slate-500'}`}>
        {linkExpiryText(link)}
      </span>
      <Select
        value={value}
        onChange={(e) => setValue(e.target.value)}
        className="!w-auto px-2 py-1 text-xs"
        disabled={saving}
      >
        {CALCULATOR_EXPIRY_OPTIONS.map((opt) => (
          <option key={opt.value} value={opt.value}>
            {opt.label}
          </option>
        ))}
      </Select>
      <Button type="button" variant="ghost" className="!px-3 !py-1 text-xs" onClick={save} disabled={saving}>
        {saving ? 'Guardando…' : 'Guardar vigencia'}
      </Button>
    </div>
  )
}

export function CalculatorTab() {
  const [data, setData] = useState({ limit: 10, used: 0, links: [] })
  const [label, setLabel] = useState('')
  const [sellerName, setSellerName] = useState('')
  const [expiresDays, setExpiresDays] = useState('')
  const [loading, setLoading] = useState(true)
  const [creating, setCreating] = useState(false)
  const [busy, setBusy] = useState('')
  const [bulkOpen, setBulkOpen] = useState(false)
  const [bulkForm, setBulkForm] = useState({ count: '10', prefix: '', expires: '' })
  const [bulkSaving, setBulkSaving] = useState(false)

  const load = useCallback(async (silent = false) => {
    try {
      const res = await listCalculatorLinks()
      setData({
        limit: res?.limit ?? 10,
        used: res?.used ?? 0,
        links: Array.isArray(res?.links) ? res.links : [],
      })
    } catch {
      /* el interceptor muestra el error */
    } finally {
      if (!silent) setLoading(false)
    }
  }, [])

  useEffect(() => {
    load()
    // Sondeo para detectar solicitudes de dispositivos sin recargar la página.
    const id = setInterval(() => load(true), 8000)
    return () => clearInterval(id)
  }, [load])

  async function handleCreate(e) {
    e.preventDefault()
    setCreating(true)
    try {
      await createCalculatorLink({
        label: label.trim(),
        seller_name: sellerName.trim() || null,
        expires_in_days: expiresDays === '' ? null : Number(expiresDays),
      })
      setLabel('')
      setSellerName('')
      setExpiresDays('')
      toast.success('Enlace creado')
      await load(true)
    } catch {
      /* el interceptor muestra el error */
    } finally {
      setCreating(false)
    }
  }

  async function handleBulkCreate(e) {
    e.preventDefault()
    const count = Number(bulkForm.count)
    if (!Number.isInteger(count) || count < 1) {
      return toast.error('Indica una cantidad válida de enlaces')
    }
    setBulkSaving(true)
    try {
      const links = await createCalculatorLinksBulk({
        count,
        label_prefix: bulkForm.prefix.trim() || null,
        expires_in_days: bulkForm.expires === '' ? null : Number(bulkForm.expires),
      })
      toast.success(`${links.length} enlace(s) generado(s)`)
      setBulkOpen(false)
      setBulkForm({ count: '10', prefix: '', expires: '' })
      await load(true)
      downloadLinksCsv(links)
    } catch {
      /* el interceptor muestra el error */
    } finally {
      setBulkSaving(false)
    }
  }

  function downloadLinksCsv(links) {
    const rows = [
      ['Nombre', 'Enlace'],
      ...links.map((l) => [l.label || '', calculatorUrlFor(l)]),
    ]
    const csv = rows
      .map((r) => r.map((c) => `"${String(c).replace(/"/g, '""')}"`).join(','))
      .join('\n')
    const blob = new Blob(['﻿' + csv], { type: 'text/csv;charset=utf-8' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = 'enlaces-calculadora.csv'
    a.click()
    URL.revokeObjectURL(a.href)
  }

  async function copyLink(link) {
    const url = calculatorUrlFor(link)
    try {
      await navigator.clipboard.writeText(url)
      toast.success('Enlace copiado al portapapeles')
    } catch {
      window.prompt('Copia el enlace de la calculadora', url)
    }
  }

  async function runAction(kind, link, action, successMessage) {
    const key = `${kind}:${link.id}`
    setBusy(key)
    try {
      await action(link.id)
      toast.success(successMessage)
      await load(true)
    } catch {
      /* el interceptor muestra el error */
    } finally {
      setBusy('')
    }
  }

  async function handleDelete(link) {
    const name = link.label || `Enlace #${link.id}`
    if (!window.confirm(`Se eliminará definitivamente "${name}". ¿Continuar?`)) return
    const key = `delete:${link.id}`
    setBusy(key)
    try {
      await deleteCalculatorLink(link.id)
      toast.success('Enlace eliminado')
      await load(true)
    } catch {
      /* el interceptor muestra el error */
    } finally {
      setBusy('')
    }
  }

  const pending = data.links.filter((l) => l.status === 'pending')
  const limitReached = data.used >= data.limit

  if (loading) {
    return <p className="text-sm text-slate-400">Cargando enlaces de la calculadora…</p>
  }

  return (
    <div className="space-y-4">
      <div className="rounded-2xl border border-slate-800 bg-slate-900 p-6">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h3 className="font-bold text-slate-100">Enlaces públicos de la calculadora</h3>
            <p className="mt-1 max-w-2xl text-sm text-slate-400">
              Cada enlace se autoriza en un solo dispositivo. Cuando un equipo nuevo abre el
              enlace, aparecerá aquí para que apruebes o rechaces su acceso.
            </p>
          </div>
          <span
            className={`rounded-full px-3 py-1 text-sm font-bold ${
              limitReached ? 'bg-red-500/10 text-red-300' : 'bg-blue-500/10 text-blue-300'
            }`}
          >
            {data.used} / {data.limit} enlaces
          </span>
        </div>

        <form onSubmit={handleCreate} className="mt-4 flex flex-col gap-3 sm:flex-row">
          <Input
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            placeholder="Nombre del enlace (ej: Vendedor 001)"
            maxLength={120}
            disabled={limitReached}
          />
          <Input
            value={sellerName}
            onChange={(e) => setSellerName(e.target.value)}
            placeholder="Nombre del vendedor (ej: Juan Pérez)"
            maxLength={120}
            disabled={limitReached}
          />
          <Select
            value={expiresDays}
            onChange={(e) => setExpiresDays(e.target.value)}
            disabled={limitReached}
            className="sm:!w-56"
          >
            {CALCULATOR_EXPIRY_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </Select>
          <Button type="submit" disabled={creating || limitReached}>
            {creating ? 'Creando…' : '+ Crear enlace'}
          </Button>
          {!limitReached && (
            <Button type="button" variant="ghost" onClick={() => setBulkOpen(true)}>
              ⇩ Generar en lote
            </Button>
          )}
        </form>

        {limitReached && (
          <p className="mt-3 rounded-lg border border-red-500/20 bg-red-500/5 p-3 text-sm text-red-300">
            Alcanzaste el límite de {data.limit} enlaces. Revoca un enlace que ya no uses o pide
            al Super Admin que amplíe el límite.
          </p>
        )}

        {pending.length > 0 && (
          <p className="mt-3 rounded-lg border border-amber-500/20 bg-amber-500/5 p-3 text-sm text-amber-300">
            Hay {pending.length} dispositivo{pending.length === 1 ? '' : 's'} esperando
            aprobación.
          </p>
        )}
      </div>

      {data.links.length === 0 ? (
        <div className="rounded-2xl border border-slate-800 bg-slate-900 p-8 text-center">
          <p className="text-4xl">🔗</p>
          <p className="mt-3 font-semibold text-slate-200">Aún no hay enlaces</p>
          <p className="mt-1 text-sm text-slate-500">
            Crea el primer enlace y compártelo con el dispositivo que usará la calculadora.
          </p>
        </div>
      ) : (
        <div className="space-y-3">
          {data.links.map((link) => {
            const expired = isLinkExpired(link)
            const badge = expired && link.status !== 'revoked'
              ? { label: 'Vencido', className: 'bg-red-500/15 text-red-300' }
              : CALCULATOR_LINK_STATUS[link.status] || {
                  label: link.status,
                  className: 'bg-slate-500/10 text-slate-300',
                }
            const url = calculatorUrlFor(link)
            const isBusy = (kind) => busy === `${kind}:${link.id}`

            return (
              <div
                key={link.id}
                className="space-y-3 rounded-2xl border border-slate-800 bg-slate-900 p-5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <p className="font-semibold text-slate-100">
                      {link.seller_name || link.label || `Enlace #${link.id}`}
                    </p>
                    {link.seller_name && link.label && link.seller_name !== link.label && (
                      <p className="text-xs text-slate-500">{link.label}</p>
                    )}
                    <p className="text-xs text-slate-500">
                      Creado el {formatCalculatorDate(link.created_at)}
                    </p>
                  </div>
                  <span className={`rounded-full px-2.5 py-0.5 text-xs font-bold ${badge.className}`}>
                    {badge.label}
                  </span>
                </div>

                {link.status !== 'revoked' && (
                  <div className="flex flex-col gap-2 sm:flex-row">
                    <input
                      type="text"
                      value={url}
                      readOnly
                      onFocus={(e) => e.target.select()}
                      className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-xs text-slate-300"
                    />
                    <Button type="button" variant="ghost" onClick={() => copyLink(link)}>
                      📋 Copiar
                    </Button>
                  </div>
                )}

                {link.status === 'pending' && (
                  <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-3">
                    <p className="text-sm text-amber-200">
                      Solicitud de:{' '}
                      <span className="font-semibold">
                        {link.pending_device_name || 'Dispositivo sin nombre'}
                      </span>
                    </p>
                    {link.pending_requested_at && (
                      <p className="mt-1 text-xs text-amber-300/70">
                        Solicitado el {formatCalculatorDate(link.pending_requested_at)}
                      </p>
                    )}
                    <div className="mt-3 flex flex-wrap gap-2">
                      <Button
                        type="button"
                        variant="success"
                        disabled={isBusy('approve')}
                        onClick={() =>
                          runAction('approve', link, approveCalculatorLink, 'Dispositivo aprobado')
                        }
                      >
                        {isBusy('approve') ? 'Aprobando…' : '✓ Aprobar'}
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        disabled={isBusy('reject')}
                        onClick={() =>
                          runAction('reject', link, rejectCalculatorLink, 'Solicitud rechazada')
                        }
                      >
                        {isBusy('reject') ? 'Rechazando…' : '✕ Rechazar'}
                      </Button>
                    </div>
                  </div>
                )}

                {link.status === 'active' && (
                  <p className="text-sm text-slate-400">
                    Vinculado a:{' '}
                    <span className="font-semibold text-slate-200">
                      {link.device_name || 'Dispositivo autorizado'}
                    </span>
                    {link.approved_at && (
                      <span className="text-xs text-slate-500">
                        {' '}
                        · aprobado el {formatCalculatorDate(link.approved_at)}
                      </span>
                    )}
                  </p>
                )}

                {link.status === 'available' && (
                  <p className="text-sm text-slate-400">
                    Sin dispositivo vinculado. Comparte el enlace; el primer equipo que lo abra
                    quedará pendiente de tu aprobación.
                  </p>
                )}

                {link.status === 'revoked' && (
                  <p className="text-sm text-slate-400">
                    Enlace revocado. Ya no permite el acceso de ningún dispositivo.
                  </p>
                )}

                {link.status !== 'revoked' && (
                  <LinkSellerEditor key={`seller-${link.id}-${link.seller_name || ''}`} link={link} onSaved={() => load(true)} />
                )}

                {link.status !== 'revoked' && (
                  <LinkExpirationEditor link={link} onSaved={() => load(true)} />
                )}

                <div className="flex flex-wrap gap-2">
                  {link.status === 'active' && (
                    <Button
                      type="button"
                      variant="warning"
                      disabled={isBusy('reset')}
                      onClick={() =>
                        runAction(
                          'reset',
                          link,
                          resetCalculatorDevice,
                          'Dispositivo liberado; el enlace puede autorizarse en otro equipo',
                        )
                      }
                    >
                      {isBusy('reset') ? 'Liberando…' : 'Liberar dispositivo'}
                    </Button>
                  )}

                  {link.status !== 'revoked' && (
                    <Button
                      type="button"
                      variant="danger"
                      disabled={isBusy('revoke')}
                      onClick={() =>
                        runAction('revoke', link, revokeCalculatorLink, 'Enlace revocado')
                      }
                    >
                      {isBusy('revoke') ? 'Revocando…' : 'Revocar enlace'}
                    </Button>
                  )}

                  {link.status === 'revoked' && (
                    <Button
                      type="button"
                      variant="ghost"
                      disabled={isBusy('delete')}
                      onClick={() => handleDelete(link)}
                    >
                      {isBusy('delete') ? 'Eliminando…' : 'Eliminar'}
                    </Button>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      )}

      {/* Modal generar enlaces en lote */}
      <Modal open={bulkOpen} onClose={() => setBulkOpen(false)} title="Generar enlaces en lote" wide>
        <form onSubmit={handleBulkCreate} className="space-y-4">
          <p className="text-sm text-slate-400">
            Crea varios enlaces de una vez (por ejemplo, uno por vendedor). Las etiquetas quedan
            numeradas y al finalizar se descarga un CSV con todos los enlaces listos para compartir.
            Cupo disponible: <span className="font-bold text-slate-200">{data.limit - data.used}</span>.
          </p>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <Field label="Cantidad" hint="Máx. 1000 por vez">
              <Input
                type="number"
                min="1"
                max="1000"
                value={bulkForm.count}
                onChange={(e) => setBulkForm({ ...bulkForm, count: e.target.value })}
                required
              />
            </Field>
            <Field label="Prefijo de nombre" hint="Ej: Vendedor">
              <Input
                value={bulkForm.prefix}
                onChange={(e) => setBulkForm({ ...bulkForm, prefix: e.target.value })}
                maxLength={100}
                placeholder="Vendedor"
              />
            </Field>
            <Field label="Vigencia">
              <Select
                value={bulkForm.expires}
                onChange={(e) => setBulkForm({ ...bulkForm, expires: e.target.value })}
              >
                {CALCULATOR_EXPIRY_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </Select>
            </Field>
          </div>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={() => setBulkOpen(false)}>
              Cancelar
            </Button>
            <Button type="submit" variant="success" disabled={bulkSaving}>
              {bulkSaving ? 'Generando…' : 'Generar enlaces'}
            </Button>
          </div>
        </form>
      </Modal>
    </div>
  )
}
