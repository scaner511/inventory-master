import { useEffect, useState } from 'react'
import { useNavigate, Navigate } from 'react-router-dom'
import toast from 'react-hot-toast'
import { useAuth } from '../context/AuthContext.jsx'
import { forgotPassword, resetPassword } from '../api/auth.js'
import IntroSplash from '../components/IntroSplash.jsx'
import Modal from '../components/ui/Modal.jsx'
import { Button, Field, Input } from '../components/ui/Form.jsx'

const REMEMBER_KEY = 'im_remember_user'

export default function Login() {
  const { user, login } = useAuth()
  const navigate = useNavigate()

  const [username, setUsername] = useState(() => localStorage.getItem(REMEMBER_KEY) || '')
  const [password, setPassword] = useState('')
  const [remember, setRemember] = useState(Boolean(localStorage.getItem(REMEMBER_KEY)))
  const [showPass, setShowPass] = useState(false)
  const [loading, setLoading] = useState(false)
  const [loginError, setLoginError] = useState('')

  const [showRecovery, setShowRecovery] = useState(false)
  const [step, setStep] = useState(1)
  const [recUser, setRecUser] = useState('')
  const [answer, setAnswer] = useState('')
  const [resetToken, setResetToken] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [recoveryLoading, setRecoveryLoading] = useState(false)
  const [intro, setIntro] = useState(() => {
    try {
      if (sessionStorage.getItem('im_intro_seen')) return false
      sessionStorage.setItem('im_intro_seen', '1')
      return true
    } catch {
      return false
    }
  })

  useEffect(() => {
    if (user) navigate('/', { replace: true })
  }, [user, navigate])

  if (user) return <Navigate to="/" replace />

  async function handleLogin(e) {
    e.preventDefault()
    if (!username || !password) return toast.error('Completa usuario y contraseña')
    setLoginError('')
    setLoading(true)
    try {
      await login(username.trim(), password)
      if (remember) localStorage.setItem(REMEMBER_KEY, username.trim())
      else localStorage.removeItem(REMEMBER_KEY)
      navigate('/', { replace: true })
    } catch (err) {
      const detail = err?.response?.data?.detail
      setLoginError(typeof detail === 'string' ? detail : 'Usuario o contraseña incorrectos')
    } finally {
      setLoading(false)
    }
  }

  async function handleAskQuestion(e) {
    e.preventDefault()
    if (!recUser || !answer) return toast.error('Completa usuario y respuesta de seguridad')
    setRecoveryLoading(true)
    try {
      const token = await forgotPassword(recUser.trim(), answer)
      setResetToken(token)
      setStep(2)
      toast.success('Respuesta correcta. Define tu nueva contraseña.')
    } catch {
      /* error mostrado por el interceptor */
    } finally {
      setRecoveryLoading(false)
    }
  }

  async function handleReset(e) {
    e.preventDefault()
    if (newPassword.length < 6) return toast.error('La contraseña debe tener al menos 6 caracteres')
    setRecoveryLoading(true)
    try {
      await resetPassword(resetToken, newPassword)
      toast.success('Contraseña restablecida. Inicia sesión.')
      setShowRecovery(false)
      setStep(1)
      setRecUser('')
      setAnswer('')
      setNewPassword('')
      setPassword('')
    } catch {
      /* error mostrado por el interceptor */
    } finally {
      setRecoveryLoading(false)
    }
  }

  return (
    <div className="relative flex min-h-screen items-center justify-center overflow-hidden bg-[#050a18] bg-gradient-to-br from-[#050a18] via-[#0b1220] to-[#111c33] p-4">
      <style>{`
        @keyframes im-glow { 0%,100% { opacity: .35 } 50% { opacity: .75 } }
        @keyframes im-rise { from { opacity: 0; transform: translateY(16px) } to { opacity: 1; transform: none } }
      `}</style>
      <div
        className="pointer-events-none absolute left-1/2 top-1/3 h-[480px] w-[480px] -translate-x-1/2 -translate-y-1/2 rounded-full bg-blue-600/20 blur-3xl"
        style={{ animation: 'im-glow 3s ease-in-out infinite' }}
      />
      {intro && <IntroSplash onDone={() => setIntro(false)} />}
      <div className="relative w-full max-w-md" style={{ animation: 'im-rise .6s cubic-bezier(.2,.8,.2,1) .1s both' }}>
        <div className="mb-8 text-center">
          <img
            src="/favicon.png"
            alt="Inventory Master OS"
            className="mx-auto mb-4 h-42 w-42 rounded-2xl border border-slate-700 bg-white object-contain p-2 shadow-2xl"
          />
          <h1
            className="whitespace-nowrap text-xl font-extrabold uppercase text-white sm:text-2xl"
            style={{ letterSpacing: '.14em' }}
          >
            Inventory Master OS
          </h1>
          <div className="mx-auto mt-3 h-px w-56 bg-gradient-to-r from-transparent via-blue-400 to-transparent" />
          <p className="mt-3 text-sm tracking-wide text-slate-300">Control total de inventario y préstamos</p>
        </div>

        <form
          onSubmit={handleLogin}
          className="rounded-2xl border border-slate-800 bg-slate-900/80 p-6 shadow-2xl backdrop-blur"
        >
          <Field label="Usuario">
            <Input
              value={username}
              onChange={(e) => { setUsername(e.target.value); setLoginError('') }}
              placeholder="usuario"
              autoFocus
              autoComplete="username"
            />
          </Field>

          <div className="mt-4">
            <Field label="Contraseña">
              <div className="relative">
                <Input
                  type={showPass ? 'text' : 'password'}
                  value={password}
                  onChange={(e) => { setPassword(e.target.value); setLoginError('') }}
                  placeholder="contraseña"
                  autoComplete="current-password"
                  className="pr-12"
                />
                <button
                  type="button"
                  onClick={() => setShowPass((s) => !s)}
                  className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-200"
                  aria-label="Mostrar contraseña"
                >
                  {showPass ? '🙈' : '👁️'}
                </button>
              </div>
            </Field>
          </div>

          <div className="mt-3 flex items-center justify-between">
            <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-400">
              <input
                type="checkbox"
                checked={remember}
                onChange={(e) => setRemember(e.target.checked)}
                className="h-4 w-4 rounded border-slate-600 bg-slate-800 accent-blue-600"
              />
              Recordar usuario
            </label>
            <button
              type="button"
              onClick={() => {
                setShowRecovery(true)
                setStep(1)
                setRecUser(username)
              }}
              className="text-xs font-medium text-blue-400 hover:text-blue-300"
            >
              ¿Olvidaste tu contraseña?
            </button>
          </div>

          {loginError && (
            <div className="mt-4 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2.5 text-sm text-red-300">
              {loginError}
            </div>
          )}

          <Button type="submit" disabled={loading} className="mt-6 w-full py-3 text-base">
            {loading ? 'Ingresando...' : 'Iniciar Sesión'}
          </Button>
        </form>

        <p className="mt-6 text-center text-xs text-slate-500">
          Sistema multiusuario en red local · v2026
        </p>
      </div>

      {/* Modal de recuperación */}
      <Modal open={showRecovery} onClose={() => setShowRecovery(false)} title="Recuperar contraseña">
        {step === 1 ? (
          <form onSubmit={handleAskQuestion} className="space-y-4">
            <p className="text-sm text-slate-400">
              Responde la pregunta de seguridad configurada en tu cuenta para restablecer la contraseña.
            </p>
            <Field label="Usuario">
              <Input value={recUser} onChange={(e) => setRecUser(e.target.value)} placeholder="usuario" />
            </Field>
            <Field label="Respuesta de seguridad" hint="Si no la configuraste, pide al administrador que restablezca tu contraseña.">
              <Input value={answer} onChange={(e) => setAnswer(e.target.value)} placeholder="Tu respuesta" />
            </Field>
            <Button type="submit" disabled={recoveryLoading} className="w-full">
              {recoveryLoading ? 'Verificando...' : 'Continuar'}
            </Button>
          </form>
        ) : (
          <form onSubmit={handleReset} className="space-y-4">
            <Field label="Nueva contraseña">
              <Input
                type="password"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                placeholder="Mínimo 6 caracteres"
              />
            </Field>
            <Button type="submit" disabled={recoveryLoading} className="w-full" variant="success">
              {recoveryLoading ? 'Guardando...' : 'Restablecer contraseña'}
            </Button>
          </form>
        )}
      </Modal>
    </div>
  )
}
