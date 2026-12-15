import { useEffect, useRef, useState } from 'react'
import {
  approveAssistantLink,
  assistantChat,
  cancelAssistantAction,
  confirmAssistantAction,
  createAssistantLink,
  deleteAssistantLink,
  getAssistantStatus,
  listAssistantLinks,
  rejectAssistantLink,
  resetAssistantDevice,
  revokeAssistantLink,
} from '../api/index.js'
import { useAuth } from '../context/AuthContext.jsx'

const PROVIDER_LABELS = {
  anthropic: 'Claude',
  openai: 'ChatGPT',
  gemini: 'Gemini',
}

const ACTION_ICONS = {
  stock_change: '📦',
  product_create: '➕',
  appointment_create: '📅',
  loan_update: '✏️',
  loan_return: '↩️',
  loan_close: '🔒',
  create_prospect: '👤',
}

const SUGGESTIONS = [
  '¿Cómo van las ventas de este mes?',
  '¿Qué productos tienen el stock más bajo?',
  '¿Qué préstamos están vencidos?',
  '¿Hay recepciones de mercancía por vencer?',
  'Muéstrame los prospectos con mejores probabilidades',
  '¿Qué citas tengo en los próximos 7 días?',
]

function linkUrl(token) {
  return `${window.location.origin}/assistant/public/${token}`
}

function AssistantLinks({ onClose }) {
  const [data, setData] = useState(null)
  const [label, setLabel] = useState('')
  const [days, setDays] = useState('')
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(null)
  const [error, setError] = useState('')

  async function refresh() {
    try {
      setData(await listAssistantLinks())
    } catch (err) {
      setError(err?.response?.data?.detail || 'No se pudieron cargar los enlaces')
    }
  }

  useEffect(() => {
    refresh()
  }, [])

  async function run(fn) {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await fn()
      await refresh()
    } catch (err) {
      setError(err?.response?.data?.detail || 'No se pudo completar la acción')
    } finally {
      setBusy(false)
    }
  }

  async function copy(token) {
    try {
      await navigator.clipboard.writeText(linkUrl(token))
      setCopied(token)
      setTimeout(() => setCopied(null), 2000)
    } catch {
      /* clipboard no disponible */
    }
  }

  const statusBadge = {
    active: 'bg-emerald-500/15 text-emerald-300',
    pending: 'bg-amber-500/15 text-amber-300',
    available: 'bg-slate-700/40 text-slate-400',
    revoked: 'bg-red-500/15 text-red-300',
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" onClick={onClose}>
      <div
        className="max-h-[85vh] w-full max-w-2xl overflow-y-auto rounded-2xl border border-slate-700 bg-slate-900 p-6"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <div>
            <h2 className="text-lg font-bold text-slate-100">Enlaces públicos del asistente</h2>
            <p className="text-xs text-slate-500">
              Comparte el enlace con cada vendedor: el primer dispositivo que lo abra queda
              pendiente hasta que lo apruebes aquí.
            </p>
          </div>
          <button onClick={onClose} className="text-slate-400 hover:text-white">✕</button>
        </div>

        {error && <p className="mb-3 rounded-lg bg-red-500/10 px-3 py-2 text-sm text-red-300">{error}</p>}

        <div className="mb-5 flex flex-wrap items-end gap-2 rounded-xl border border-slate-800 bg-slate-950/50 p-3">
          <div className="flex-1">
            <label className="mb-1 block text-xs text-slate-500">Etiqueta (opcional)</label>
            <input
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="Ej. Vendedor 001"
              className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:border-blue-500 focus:outline-none"
            />
          </div>
          <div className="w-32">
            <label className="mb-1 block text-xs text-slate-500">Vence en (días)</label>
            <input
              value={days}
              onChange={(e) => setDays(e.target.value.replace(/\D/g, ''))}
              placeholder="Sin límite"
              className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:border-blue-500 focus:outline-none"
            />
          </div>
          <button
            disabled={busy || (data && data.used >= data.limit)}
            onClick={() =>
              run(async () => {
                await createAssistantLink({
                  label: label.trim() || null,
                  expires_in_days: days ? parseInt(days, 10) : null,
                })
                setLabel('')
                setDays('')
              })
            }
            className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white transition hover:bg-blue-500 disabled:opacity-40"
          >
            Crear enlace
          </button>
        </div>

        {data && (
          <p className="mb-3 text-xs text-slate-500">
            {data.used} de {data.limit} enlaces en uso
          </p>
        )}

        <div className="space-y-2">
          {(data?.links || []).map((l) => (
            <div key={l.id} className="rounded-xl border border-slate-800 bg-slate-950/40 p-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${statusBadge[l.status] || statusBadge.available}`}>
                  {l.status === 'active' ? 'Activo' : l.status === 'pending' ? 'Pendiente' : l.status === 'revoked' ? 'Revocado' : 'Disponible'}
                </span>
                <span className="text-sm font-medium text-slate-200">{l.label || 'Sin etiqueta'}</span>
                {l.device_name && (
                  <span className="text-xs text-slate-500">· {l.device_name}</span>
                )}
                {l.expires_at && (
                  <span className="text-xs text-slate-500">
                    · vence {new Date(l.expires_at).toLocaleDateString()}
                  </span>
                )}
                <div className="ml-auto flex flex-wrap gap-1.5">
                  <button
                    onClick={() => copy(l.token)}
                    className="rounded-lg bg-slate-800 px-2.5 py-1 text-xs text-slate-300 transition hover:text-white"
                  >
                    {copied === l.token ? '¡Copiado!' : 'Copiar URL'}
                  </button>
                  {l.status === 'pending' && l.pending_device_id && (
                    <>
                      <button
                        disabled={busy}
                        onClick={() => run(() => approveAssistantLink(l.id))}
                        className="rounded-lg bg-emerald-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-40"
                      >
                        Aprobar{l.pending_device_name ? ` (${l.pending_device_name})` : ''}
                      </button>
                      <button
                        disabled={busy}
                        onClick={() => run(() => rejectAssistantLink(l.id))}
                        className="rounded-lg bg-slate-700 px-2.5 py-1 text-xs text-slate-300 hover:text-white disabled:opacity-40"
                      >
                        Rechazar
                      </button>
                    </>
                  )}
                  {l.status === 'active' && (
                    <button
                      disabled={busy}
                      onClick={() => run(() => resetAssistantDevice(l.id))}
                      className="rounded-lg bg-slate-700 px-2.5 py-1 text-xs text-slate-300 hover:text-white disabled:opacity-40"
                    >
                      Liberar equipo
                    </button>
                  )}
                  {l.status !== 'revoked' && (
                    <button
                      disabled={busy}
                      onClick={() => run(() => revokeAssistantLink(l.id))}
                      className="rounded-lg bg-red-600/80 px-2.5 py-1 text-xs text-white hover:bg-red-600 disabled:opacity-40"
                    >
                      Revocar
                    </button>
                  )}
                  <button
                    disabled={busy}
                    onClick={() => run(() => deleteAssistantLink(l.id))}
                    className="rounded-lg bg-slate-800 px-2.5 py-1 text-xs text-red-300 hover:text-red-200 disabled:opacity-40"
                  >
                    Eliminar
                  </button>
                </div>
              </div>
              {l.status === 'active' && (
                <p className="mt-1.5 truncate text-[11px] text-slate-600">{linkUrl(l.token)}</p>
              )}
            </div>
          ))}
          {data && data.links.length === 0 && (
            <p className="py-4 text-center text-sm text-slate-500">No hay enlaces creados todavía.</p>
          )}
        </div>
      </div>
    </div>
  )
}

export default function Assistant() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin' || user?.role === 'superadmin'
  const [status, setStatus] = useState(null)
  const [messages, setMessages] = useState([])
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [showLinks, setShowLinks] = useState(false)
  const bottomRef = useRef(null)

  useEffect(() => {
    getAssistantStatus()
      .then(setStatus)
      .catch(() => setStatus({ enabled: false }))
  }, [])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, sending])

  function setActionState(msgIndex, actionId, patch) {
    setMessages((prev) =>
      prev.map((m, i) =>
        i === msgIndex
          ? { ...m, actions: (m.actions || []).map((a) => (a.id === actionId ? { ...a, ...patch } : a)) }
          : m,
      ),
    )
  }

  async function resolveAction(msgIndex, action, confirm) {
    setActionState(msgIndex, action.id, { state: 'working' })
    try {
      if (confirm) {
        const res = await confirmAssistantAction(action.id)
        setActionState(msgIndex, action.id, { state: 'done', result: res.message })
      } else {
        await cancelAssistantAction(action.id)
        setActionState(msgIndex, action.id, { state: 'cancelled', result: 'Cancelada' })
      }
    } catch (err) {
      const detail = err?.response?.data?.detail || 'No se pudo completar la acción'
      setActionState(msgIndex, action.id, { state: 'error', result: detail })
    }
  }

  async function send(text) {
    const content = (text ?? input).trim()
    if (!content || sending) return
    setInput('')
    const next = [...messages, { role: 'user', content }]
    setMessages(next)
    setSending(true)
    try {
      const res = await assistantChat(next)
      const actions = (res.pending_actions || []).map((a) => ({ ...a, state: 'pending' }))
      setMessages([...next, { role: 'assistant', content: res.reply, actions }])
    } catch (err) {
      const detail = err?.response?.data?.detail || 'No se pudo obtener respuesta del asistente'
      setMessages([...next, { role: 'assistant', content: `⚠️ ${detail}` }])
    } finally {
      setSending(false)
    }
  }

  if (status === null) {
    return <p className="text-sm text-slate-400">Verificando el asistente…</p>
  }

  if (!status.enabled) {
    return (
      <div className="mx-auto mt-16 max-w-lg rounded-2xl border border-slate-800 bg-slate-900 p-8 text-center">
        <p className="text-4xl">🤖</p>
        <h2 className="mt-3 text-lg font-bold text-slate-100">Asistente IA no configurado</h2>
        <p className="mt-2 text-sm text-slate-400">
          Este cliente no tiene un proveedor de IA configurado. Un administrador puede
          activarlo en <b>Panel Admin → Datos de la empresa → Asistente IA</b>
          (Claude, ChatGPT o Gemini con su propia API key).
        </p>
      </div>
    )
  }

  return (
    <div className="mx-auto flex h-[calc(100vh-8rem)] max-w-3xl flex-col">
      <div className="mb-3 flex items-center justify-between">
        <div>
          <h1 className="text-xl font-bold text-slate-100">Asistente IA</h1>
          <p className="text-xs text-slate-500">
            {PROVIDER_LABELS[status.provider] || 'IA'} · {status.model || ''}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {isAdmin && (
            <button
              onClick={() => setShowLinks(true)}
              className="rounded-lg bg-slate-800 px-3 py-1.5 text-xs text-slate-300 transition hover:text-white"
            >
              Enlaces públicos
            </button>
          )}
          {messages.length > 0 && (
            <button
              onClick={() => setMessages([])}
              className="rounded-lg bg-slate-800 px-3 py-1.5 text-xs text-slate-400 transition hover:text-white"
            >
              Nueva conversación
            </button>
          )}
        </div>
      </div>

      <div className="flex-1 space-y-3 overflow-y-auto rounded-2xl border border-slate-800 bg-slate-900 p-4">
        {messages.length === 0 && (
          <div className="flex h-full flex-col items-center justify-center gap-3 text-center">
            <p className="text-3xl">💬</p>
            <p className="text-sm text-slate-400">
              Pregúntame sobre ventas, inventario, prospectos o citas. Puedo consultar
              los datos reales del sistema.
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
            {m.role === 'assistant' && m.actions?.length > 0 && (
              <div className="mt-2 w-full max-w-[85%] space-y-2">
                {m.actions.map((a) => (
                  <div key={a.id} className="rounded-xl border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
                    <p className="font-semibold text-amber-300">
                      {ACTION_ICONS[a.action] || '⚡'} Confirmar acción
                    </p>
                    <p className="mt-1 text-slate-200">{a.summary}</p>
                    {a.state === 'pending' && (
                      <div className="mt-3 flex gap-2">
                        <button
                          onClick={() => resolveAction(i, a, true)}
                          className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500"
                        >
                          Confirmar
                        </button>
                        <button
                          onClick={() => resolveAction(i, a, false)}
                          className="rounded-lg bg-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:text-white"
                        >
                          Cancelar
                        </button>
                      </div>
                    )}
                    {a.state === 'working' && <p className="mt-2 text-xs text-slate-400">Procesando…</p>}
                    {a.state === 'done' && <p className="mt-2 text-xs text-emerald-300">✓ {a.result}</p>}
                    {a.state === 'cancelled' && <p className="mt-2 text-xs text-slate-500">Cancelada</p>}
                    {a.state === 'error' && <p className="mt-2 text-xs text-red-300">✕ {a.result}</p>}
                  </div>
                ))}
              </div>
            )}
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
      {showLinks && <AssistantLinks onClose={() => setShowLinks(false)} />}
    </div>
  )
}
