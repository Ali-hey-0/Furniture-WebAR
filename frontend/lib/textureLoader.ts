import {
  NoColorSpace,
  RepeatWrapping,
  SRGBColorSpace,
  Texture,
  TextureLoader,
  type WebGLRenderer
} from "three";
import { KTX2Loader } from "three/addons/loaders/KTX2Loader.js";
import type { TextureSemantic } from "@/lib/types";

interface LoaderAdapter {
  loadAsync(url: string): Promise<Texture>;
}

interface CacheEntry {
  promise: Promise<Texture>;
  texture?: Texture;
  references: number;
  lastUsed: number;
}

export interface SmartTextureLoaderOptions {
  maxEntries?: number;
  transcoderPath?: string;
  ktx2Loader?: LoaderAdapter;
  imageLoader?: LoaderAdapter;
}

function isKtx2Url(url: string): boolean {
  try {
    const parsed = new URL(url, "http://local.invalid");
    return parsed.pathname.toLowerCase().endsWith(".ktx2");
  } catch {
    return url.split(/[?#]/, 1)[0]?.toLowerCase().endsWith(".ktx2") ?? false;
  }
}

export class SmartTextureLoader {
  private readonly cache = new Map<string, CacheEntry>();
  private readonly maxEntries: number;
  private readonly ktx2Loader: LoaderAdapter;
  private readonly imageLoader: LoaderAdapter;
  private readonly ownedKtx2Loader: KTX2Loader | null;
  private rendererConfigured = false;
  private tick = 0;

  constructor(options: SmartTextureLoaderOptions = {}) {
    this.maxEntries = Math.max(1, Math.floor(options.maxEntries ?? 18));
    this.imageLoader = options.imageLoader ?? new TextureLoader();

    if (options.ktx2Loader) {
      this.ktx2Loader = options.ktx2Loader;
      this.ownedKtx2Loader = null;
    } else {
      const loader = new KTX2Loader();
      loader.setTranscoderPath(options.transcoderPath ?? "/basis/");
      loader.setWorkerLimit(2);
      this.ktx2Loader = loader;
      this.ownedKtx2Loader = loader;
    }
  }

  configureRenderer(renderer: WebGLRenderer): void {
    if (this.rendererConfigured) {
      return;
    }
    this.ownedKtx2Loader?.detectSupport(renderer);
    this.rendererConfigured = true;
  }

  async acquire(url: string, semantic: TextureSemantic): Promise<Texture> {
    const key = this.cacheKey(url, semantic);
    const existing = this.cache.get(key);
    if (existing) {
      existing.references += 1;
      existing.lastUsed = ++this.tick;
      return existing.promise;
    }

    if (isKtx2Url(url) && this.ownedKtx2Loader && !this.rendererConfigured) {
      throw new Error(
        "KTX2 loader requires configureRenderer(renderer) before the first KTX2 load"
      );
    }

    const entry: CacheEntry = {
      promise: Promise.resolve(null as unknown as Texture),
      references: 1,
      lastUsed: ++this.tick
    };
    const loader = isKtx2Url(url) ? this.ktx2Loader : this.imageLoader;
    entry.promise = loader
      .loadAsync(url)
      .then((texture) => {
        this.configureTexture(texture, semantic);
        entry.texture = texture;
        this.evictUnused();
        return texture;
      })
      .catch((error: unknown) => {
        this.cache.delete(key);
        const message = error instanceof Error ? error.message : String(error);
        throw new Error(`Failed to load ${semantic} texture "${url}": ${message}`);
      });

    this.cache.set(key, entry);
    return entry.promise;
  }

  load(url: string, semantic: TextureSemantic): Promise<Texture> {
    return this.acquire(url, semantic);
  }

  release(url: string, semantic: TextureSemantic): void {
    const entry = this.cache.get(this.cacheKey(url, semantic));
    if (!entry) {
      return;
    }
    entry.references = Math.max(0, entry.references - 1);
    entry.lastUsed = ++this.tick;
    this.evictUnused();
  }

  disposeTexture(texture: Texture): void {
    for (const [key, entry] of this.cache.entries()) {
      if (entry.texture === texture) {
        this.cache.delete(key);
      }
    }
    texture.dispose();
  }

  clear(): void {
    for (const entry of this.cache.values()) {
      entry.texture?.dispose();
    }
    this.cache.clear();
    this.ownedKtx2Loader?.dispose();
    this.rendererConfigured = false;
  }

  get cacheSize(): number {
    return this.cache.size;
  }

  private cacheKey(url: string, semantic: TextureSemantic): string {
    return `${semantic}:${url}`;
  }

  private configureTexture(texture: Texture, semantic: TextureSemantic): void {
    texture.colorSpace = semantic === "albedo" ? SRGBColorSpace : NoColorSpace;
    texture.wrapS = RepeatWrapping;
    texture.wrapT = RepeatWrapping;
    texture.flipY = false;
    texture.needsUpdate = true;
  }

  private evictUnused(): void {
    if (this.cache.size <= this.maxEntries) {
      return;
    }

    const candidates = [...this.cache.entries()]
      .filter(([, entry]) => entry.references === 0 && entry.texture)
      .sort((left, right) => left[1].lastUsed - right[1].lastUsed);

    for (const [key, entry] of candidates) {
      if (this.cache.size <= this.maxEntries) {
        break;
      }
      this.cache.delete(key);
      entry.texture?.dispose();
    }
  }
}

export const smartTextureLoader = new SmartTextureLoader();
