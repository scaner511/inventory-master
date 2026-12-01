import { useEffect, useRef, useState } from 'react'
import { Navigate, useParams } from 'react-router-dom'
import {
  getPublicAssistantStatus,
  publicAssistantChat,
  requestPublicAssistantAccess,
} from '../api/index.js'
import { API_BASE } from '../api/client.js'

const DEVICE_KEY = 'im_asst_device_id'
const LAST_TOKEN_KEY = 'im_asst_last_token'
const MAX_HISTORY = 30

function getDeviceId() {
  try {
    let id = localStorage.getItem(DEVICE_KEY)
    if (!id) {
      id =
        globalThis.crypto?.randomUUID?.() ||
        `dev-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`
      localStorage.setItem(DEVICE_KEY, id)
    }
    return id
  } catch {
    return `dev-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`
  }
}

function describeDevice() {
  const ua = navigator.userAgent || ''
  let platform = 'Dispositivo'
  if (/iPad|Tablet/i.test(ua)) platform = 'Tablet'
  else if (/iPhone/i.test(ua)) platform = 'iPhone'
  else if (/Android/i.test(ua)) platform = 'Android'
  else if (/Windows/i.test(ua)) platform = 'Windows'
  else if (/Macintosh|Mac OS X/i.test(ua)) platform = 'Mac'
  else if (/Linux/i.test(ua)) platform = 'Linux'

  let browser = 'Navegador'
  if (/Edg\//.test(ua)) browser = 'Edge'
  else if (/Chrome\//.test(ua)) browser = 'Chrome'
  else if (/Safari\//.test(ua)) browser = 'Safari'
  else if (/Firefox\//.test(ua)) browser = 'Firefox'

  return `${platform} · ${browser}`.slice(0, 120)
}

function Centered({ children }) {
  return (
    <div className="flex min-h-screen items-center justify-center bg-[#0b1220] p-4">
      <div className="w-full max-w-md rounded-2xl border border-slate-800 bg-slate-900 p-8 text-center shadow-xl">
        {children}
      </div>
    </div>
  )
}

function Spinner() {
  return (
    <div className="mx-auto h-10 w-10 animate-spin rounded-full border-4 border-blue-500 border-t-transparent" />
  )
}

const SUGGESTIONS = [
  '¿Cómo van las ventas de este mes?',
  '¿Qué productos tienen el stock más bajo?',
  '¿Qué préstamos están vencidos?',
  '¿Hay recepciones de mercancía por vencer?',
  'Muéstrame los prospectos con mejores probabilidades',
  '¿Qué citas tengo en los próximos 7 días?',
]

function PublicChat({ token, info }) {
  const [messages, setMessages] = useState([])
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const bottomRef = useRef(null)

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, sending])

  async function send(text) {
    const content = (text ?? input).trim()
    if (!content || sending) return
    setInput('')
    const next = [...messages, { role: 'user', content }]
    setMessages(next)
    setSending(true)
    try {
      const res = await publicAssistantChat(token, getDeviceId(), next.slice(-MAX_HISTORY))
      setMessages([...next, { role: 'assistant', content: res.reply }])
    } catch (err) {
      const detail = err?.message || 'No se pudo obtener respuesta del asistente'
      setMessages([...next, { role: 'assistant', content: `⚠️ ${detail}` }])
    } finally {
      setSending(false)
    }
  }

  return (
    <div className="mx-auto flex h-full min-h-[26rem] w-full max-w-3xl flex-1 flex-col">
      <div className="mb-3 flex items-center justify-between">
        <div>
          <h1 className="text-xl font-bold text-slate-100">Asistente IA</h1>
          <p className="text-xs text-slate-500">
            {info.tenant_name || ''}
            {info.label ? ` · ${info.label}` : ''}
          </p>
        </div>
        {messages.length > 0 && (
          <button
            onClick={() => setMessages([])}
            className="rounded-lg bg-slate-800 px-3 py-1.5 text-xs text-slate-400 transition hover:text-white"
          >
            Nueva conversación
          </button>
        )}
      </div>

      <div className="flex-1 space-y-3 overflow-y-auto rounded-2xl border border-slate-800 bg-slate-900 p-4">
        {messages.length === 0 && (
          <div className="flex h-full flex-col items-center justify-center gap-3 text-center">
            <p className="text-3xl">💬</p>
            <p className="text-sm text-slate-400">
              Pregúntame sobre ventas, inventario, prospectos o citas.
            </p>
            <div className="flex flex-wrap justify-center gap-2">
              {SUGGESTIONS.map((s) => (
                <button
                  key={s}
                  onClick={() => send(s)}
                  className="rounded-full border border-slate-700 bg-slate-800/60 px-3 py-1.5 text-xs text-slate-300 transition hover:border-blue-500/50 hover:text-white"
                >
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((m, i) => (
          <div
            key={i}
            className={`flex ${m.role === 'user' ? 'justify-end' : 'justify-start'}`}
          >
            <div
              className={`max-w-[85%] whitespace-pre-wrap rounded-2xl px-4 py-2.5 text-sm leading-relaxed ${
                m.role === 'user'
                  ? 'bg-blue-600 text-white'
                  : 'bg-slate-800 text-slate-200'
              }`}
            >
              {m.content}
            </div>
          </div>
        ))}

        {sending && (
          <div className="flex justify-start">
            <div className="rounded-2xl bg-slate-800 px-4 py-2.5 text-sm text-slate-400">
              Pensando…
            </div>
          </div>
        )}
        <div ref={bottomRef} />
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault()
          send()
        }}
        className="mt-3 flex gap-2"
      >
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Escribe tu pregunta…"
          className="flex-1 rounded-xl border border-slate-700 bg-slate-900 px-4 py-2.5 text-sm text-white placeholder-slate-500 focus:border-blue-500 focus:outline-none"
          disabled={sending}
        />
        <button
          type="submit"
          disabled={sending || !input.trim()}
          className="rounded-xl bg-blue-600 px-5 py-2.5 text-sm font-semibold text-white transition hover:bg-blue-500 disabled:opacity-40"
        >
          Enviar
        </button>
      </form>
    </div>
  )
}

export default function PublicAssistant() {
  const { token } = useParams()
  const [info, setInfo] = useState(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)

  let lastToken = null
  try {
    lastToken = localStorage.getItem(LAST_TOKEN_KEY)
  } catch {
    lastToken = null
  }

  useEffect(() => {
    if (!token) return
    try {
      localStorage.setItem(LAST_TOKEN_KEY, token)
    } catch {
      /* almacenamiento no disponible */
    }
  }, [token])

  useEffect(() => {
    if (!token) {
      setLoading(false)
      return
    }
    let cancelled = false
    let timer = null
    const deviceId = getDeviceId()
    const deviceName = describeDevice()

    async function check(claim = false) {
      try {
        const data = claim
          ? await requestPublicAssistantAccess(token, deviceId, deviceName)
          : await getPublicAssistantStatus(token, deviceId)
        if (cancelled) return
        setInfo(data)
        setError('')
        setLoading(false)
        if (data.status === 'pending') {
          timer = setTimeout(() => check(false), 5000)
        } else if (data.status === 'active') {
          timer = setTimeout(() => check(false), 120000)
        }
      } catch (err) {
        if (cancelled) return
        setError(err?.message || 'No se pudo abrir el enlace del asistente')
        setInfo(null)
        setLoading(false)
      }
    }

    check(true)
    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
    }
  }, [token])

  if (!token) {
    if (lastToken) {
      return <Navigate to={`/assistant/public/${lastToken}`} replace />
    }
    return (
      <Centered>
        <div className="mb-4 text-4xl">🔒</div>
        <h1 className="mb-2 text-xl font-bold text-white">Enlace requerido</h1>
        <p className="text-sm text-slate-400">
          Para usar el asistente necesitas el enlace público que te compartieron.
        </p>
      </Centered>
    )
  }

  if (loading) {
    return (
      <Centered>
        <Spinner />
        <p className="mt-4 text-sm text-slate-400">Verificando enlace…</p>
      </Centered>
    )
  }

  if (error) {
    return (
      <Centered>
        <div className="mb-4 text-4xl">⚠️</div>
        <h1 className="mb-2 text-xl font-bold text-white">No se pudo abrir el enlace</h1>
        <p className="mb-4 text-sm text-slate-400">{error}</p>
        <button
          onClick={() => window.location.reload()}
          className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700"
        >
          Reintentar
        </button>
      </Centered>
    )
  }

  if (info?.status === 'pending') {
    return (
      <Centered>
        <div className="mb-4 text-4xl">⏳</div>
        <h1 className="mb-2 text-xl font-bold text-white">Solicitud enviada</h1>
        <p className="mb-3 text-sm text-slate-400">
          Este dispositivo está esperando la aprobación del administrador
          {info.tenant_name ? ` de ${info.tenant_name}` : ''}.
        </p>
        <p className="mb-5 text-xs text-slate-500">
          Deja esta ventana abierta: se actualizará automáticamente cuando sea aprobado.
        </p>
        <Spinner />
      </Centered>
    )
  }

  if (info?.status === 'in_use') {
    return (
      <Centered>
        <div className="mb-4 text-4xl">📵</div>
        <h1 className="mb-2 text-xl font-bold text-white">Enlace en uso</h1>
        <p className="text-sm text-slate-400">
          {info.message || 'Este enlace ya está vinculado a otro dispositivo.'}
        </p>
        <p className="mt-3 text-xs text-slate-500">
          Si necesitas usarlo en este equipo, pide al administrador que libere el
          enlace o te cree uno nuevo.
        </p>
      </Centered>
    )
  }

  if (info?.status === 'expired' || info?.status === 'revoked' || info?.status === 'disabled') {
    return (
      <Centered>
        <div className="mb-4 text-4xl">🔒</div>
        <h1 className="mb-2 text-xl font-bold text-white">Enlace no disponible</h1>
        <p className="text-sm text-slate-400">
          {info.message || 'Este enlace ya no está activo.'}
        </p>
      </Centered>
    )
  }

  if (info?.status === 'available') {
    return (
      <Centered>
        <div className="mb-4 text-4xl">🔓</div>
        <h1 className="mb-2 text-xl font-bold text-white">Enlace liberado</h1>
        <p className="text-sm text-slate-400">
          {info.message || 'Este enlace no tiene un dispositivo autorizado.'}
        </p>
        <button
          onClick={() => window.location.reload()}
          className="mt-4 rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700"
        >
          Solicitar acceso de nuevo
        </button>
      </Centered>
    )
  }

  return (
    <PublicShell token={token} info={info}>
      <PublicChat key={token} token={token} info={info} />
    </PublicShell>
  )
}

// Mismo aspecto que el Layout de la plataforma: sidebar con logo y header
// con la marca, pero sin menú ni sesión (solo el asistente).
function PublicShell({ token, info, children }) {
  const [logoFailed, setLogoFailed] = useState(false)
  const logoUrl = `${API_BASE}/assistant/public/${encodeURIComponent(token)}/logo`

  return (
    <div className="flex min-h-screen bg-[#0b1220]">
      <aside className="sticky top-0 hidden h-screen w-64 flex-col overflow-y-auto border-r border-slate-800 bg-[#050a18] p-3 md:flex">
        <div className="mb-3 mt-1 flex flex-col items-center gap-0.5">
          {!logoFailed ? (
            <div className="flex h-[168px] w-[168px] items-center justify-center overflow-hidden rounded-3xl border border-slate-700 bg-white">
              <img
                src={logoUrl}
                alt="Logo"
                className="h-full w-full object-contain p-2"
                onError={() => setLogoFailed(true)}
              />
            </div>
          ) : (
            <div className="flex h-[168px] w-[168px] items-center justify-center rounded-3xl bg-gradient-to-br from-blue-500 to-indigo-600 text-6xl">
              📦
            </div>
          )}
          {info.tenant_name && (
            <p className="mt-1 text-center text-[11px] font-bold text-slate-100">{info.tenant_name}</p>
          )}
        </div>

        <nav className="flex flex-col gap-0.5">
          <div className="flex items-center gap-2 rounded-md bg-blue-600 px-2 py-[7px] text-[10px] font-medium leading-tight text-white shadow-lg shadow-blue-600/20">
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
              <path d="M8 10h8m-8 4h5M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
            </svg>
            Asistente IA
          </div>
        </nav>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex items-center gap-4 border-b border-slate-800 bg-[#0b1220]/90 px-4 py-3 backdrop-blur md:px-8">
          <h1 className="text-lg font-bold text-blue-400 md:text-xl">INVENTORY MASTER OS</h1>
          <div className="ml-auto hidden text-right sm:block">
            <p className="text-sm font-semibold text-slate-200">{info.tenant_name || 'Asistente IA'}</p>
            <p className="text-xs text-slate-400">Acceso por enlace</p>
          </div>
        </header>

        <main className="flex flex-1 flex-col p-4 md:p-8">{children}</main>
      </div>
    </div>
  )
}
