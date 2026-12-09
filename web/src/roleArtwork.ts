import artwork from 'virtual:role-artwork'

const scenes = new WeakMap<HTMLElement, {
  key: string
  placeholder: ChildNode[]
  images: Map<string, Promise<HTMLImageElement>>
}>()

export function retryRoleArtwork(stage: HTMLElement): void {
  const scene = scenes.get(stage)
  if (scene && stage.dataset.artworkState === scene.key && stage.dataset.artworkMode !== 'layered') {
    void showRoleArtwork(stage, scene.key, true)
  }
}

export async function showRoleArtwork(stage: HTMLElement, key: string, retry = false): Promise<void> {
  const config = artwork
  if (!config) return
  let scene = scenes.get(stage)
  if (!scene) {
    scene = { key: '', placeholder: [...stage.childNodes], images: new Map() }
    scenes.set(stage, scene)
    stage.style.setProperty('--portrait-ratio', `${config.canvas.width} / ${config.canvas.height}`)
    stage.classList.add('portrait-stage')
  }
  if (scene.key === key && !retry) return
  const { images, placeholder } = scene
  const baseUrl = `${import.meta.env.BASE_URL}${config.prefix}/`
  // Distinguish a request that returns to the same key while an earlier decode is pending.
  const request = { ...scene, key }
  scenes.set(stage, request)

  function load(file: string, layer: string): Promise<HTMLImageElement> {
    const cacheKey = `${layer}:${file}`
    const cached = images.get(cacheKey)
    if (cached) return cached
    const image = new Image()
    image.alt = ''
    image.setAttribute('aria-hidden', 'true')
    image.className = `portrait-layer portrait-${layer}`
    image.src = `${baseUrl}${file}`
    const decoding = image.decode().then(() => image).catch(error => {
      images.delete(cacheKey)
      throw error
    })
    images.set(cacheKey, decoding)
    return decoding
  }

  function render(mode: string, nodes: Node[]): void {
    if (scenes.get(stage) !== request) return
    stage.classList.remove('portrait-can-blink')
    stage.replaceChildren(...nodes)
    stage.dataset.artworkMode = mode
    stage.dataset.artworkState = key
  }

  try {
    const combination = config.combinations[key]
    const layers = await Promise.all(config.layerOrder.flatMap(layer => {
      const id = combination?.[layer]
      return id ? [load(config.assets[id], layer)] : []
    }))
    if (!layers.length) throw new Error('Missing portrait combination')
    render('layered', layers)
    if (!key.startsWith('quiet.') && scenes.get(stage) === request) {
      const blink = await load(config.assets['eyes.quiet'], 'blink').catch(() => null)
      if (blink && scenes.get(stage) === request) {
        stage.append(blink)
        stage.classList.add('portrait-can-blink')
      }
    }
  } catch {
    for (const file of [config.assets[config.fallback], config.fallbackPng]) {
      try {
        render('fallback', [await load(file, 'fallback')])
        return
      } catch {
        if (scenes.get(stage) !== request) return
      }
    }
    render('placeholder', placeholder)
  }
}
