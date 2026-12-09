declare module 'virtual:role-artwork' {
  type Layer = 'base' | 'eyes' | 'mouth' | 'brow' | 'effect'
  const artwork: {
    prefix: string
    canvas: { width: number; height: number }
    layerOrder: Layer[]
    combinations: Record<string, Record<Layer, string | null>>
    assets: Record<string, string>
    fallback: string
    fallbackPng: string
  } | null
  export default artwork
}
