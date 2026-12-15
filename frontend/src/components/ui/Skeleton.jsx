// Esqueleto de carga: muestra la forma del contenido mientras llegan los datos.
export function SkeletonRows({ rows = 5 }) {
  return (
    <div className="space-y-2 animate-pulse rounded-2xl border border-slate-800 bg-slate-900 p-4">
      {Array.from({ length: rows }).map((_, i) => (
        <div key={i} className="h-10 rounded-lg bg-slate-800/70" />
      ))}
    </div>
  )
}

export function SkeletonCards({ count = 4 }) {
  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3 animate-pulse">
      {Array.from({ length: count }).map((_, i) => (
        <div key={i} className="h-28 rounded-2xl border border-slate-800 bg-slate-900 p-5">
          <div className="h-3 w-1/3 rounded bg-slate-800" />
          <div className="mt-4 h-7 w-1/2 rounded bg-slate-800" />
        </div>
      ))}
    </div>
  )
}
