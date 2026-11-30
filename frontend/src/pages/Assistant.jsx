import { useEffect, useRef, useState } from 'react'
import { getAssistantStatus, assistantChat } from '../api/index.js'

const PROVIDER_LABELS = {
  anthropic: 'Claude',
  openai: 'ChatGPT',
  gemini: 'Gemini',
}

const SUGGESTIONS = [
  '¿Cómo van las ventas de este mes?',
  '¿Qué productos tienen el stock más bajo?',
  'Muéstrame los prospectos con mejores probabilidades',
  '¿Qué citas tengo en los próximos 7 días?',
]

export default function Assistant() {
  const [status, setStatus] = useState(null)
  const [messages, setMessages] = useState([])
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const bottomRef = useRef(null)

  useEffect(() => {
    getAssistantStatus()
      .then(setStatus)
      .catch(() => setStatus({ enabled: false }))
  }, [])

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
      const res = await assistantChat(next)
      setMessages([...next, { role: 'assistant', content: res.reply }])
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
          Este cliente no tiene Claude (Anthropic) habilitado. El Super Admin debe
          configurarlo en el panel del cliente: proveedor <b>Anthropic</b>, API key y
          modelo (Claude Sonnet 4.5 recomendado).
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
