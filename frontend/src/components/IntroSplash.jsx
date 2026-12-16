import { useEffect, useRef, useState } from 'react'

// Intro de entrada para la pantalla de login: aparece una vez por sesión.
// Toca la pantalla o haz clic para saltarla.
const SHOW_MS = 4600
const FADE_MS = 600

export default function IntroSplash({ onDone }) {
  const [leaving, setLeaving] = useState(false)
  const doneRef = useRef(onDone)
  doneRef.current = onDone

  useEffect(() => {
    const fade = setTimeout(() => setLeaving(true), SHOW_MS)
    const done = setTimeout(() => doneRef.current?.(), SHOW_MS + FADE_MS)
    return () => {
      clearTimeout(fade)
      clearTimeout(done)
    }
  }, [])

  return (
    <div
      onClick={() => doneRef.current?.()}
      className={`fixed inset-0 z-50 flex cursor-pointer items-center justify-center overflow-hidden bg-[#050a18] transition-opacity duration-500 ${
        leaving ? 'opacity-0' : 'opacity-100'
      }`}
    >
      <style>{`
        @keyframes im-glow { 0%,100% { opacity: .35 } 50% { opacity: .75 } }
        @keyframes im-logo { from { opacity: 0; transform: translateY(18px) scale(.92) } to { opacity: 1; transform: none } }
        @keyframes im-title { from { opacity: 0; letter-spacing: .6em } to { opacity: 1; letter-spacing: .18em } }
        @keyframes im-line { from { transform: scaleX(0) } to { transform: scaleX(1) } }
        @keyframes im-bar { from { width: 0% } to { width: 100% } }
      `}</style>

      <div
        className="pointer-events-none absolute left-1/2 top-1/2 h-[520px] w-[520px] -translate-x-1/2 -translate-y-1/2 rounded-full bg-blue-600/20 blur-3xl"
        style={{ animation: 'im-glow 3s ease-in-out infinite' }}
      />

      <div className="relative flex flex-col items-center px-6 text-center">
        <img
          src="/favicon.png"
          alt=""
          className="mb-8 h-28 w-28 rounded-3xl border border-slate-700 bg-white object-contain p-2 shadow-2xl"
          style={{ animation: 'im-logo 1s cubic-bezier(.2,.8,.2,1) both' }}
        />
        <h1
          className="text-2xl font-extrabold uppercase text-white sm:text-3xl"
          style={{ animation: 'im-title 1.2s cubic-bezier(.2,.8,.2,1) .3s both' }}
        >
          Inventory Master OS
        </h1>
        <div
          className="mt-4 h-px w-64 origin-center bg-gradient-to-r from-transparent via-blue-400 to-transparent"
          style={{ animation: 'im-line 1s ease-out .6s both' }}
        />
        <p
          className="mt-4 text-sm tracking-wide text-slate-300"
          style={{ animation: 'im-logo .9s ease-out .9s both' }}
        >
          Control total de inventario, préstamos y ventas
        </p>

        <div className="mt-10 h-1 w-56 overflow-hidden rounded-full bg-slate-800">
          <div
            className="h-full rounded-full bg-gradient-to-r from-blue-500 to-indigo-400"
            style={{ animation: `im-bar ${SHOW_MS}ms ease-in-out both` }}
          />
        </div>
        <p className="mt-6 text-[11px] text-slate-400">Toca para continuar</p>
      </div>
    </div>
  )
}
