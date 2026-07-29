import { describe, expect, it, vi } from "vitest";
import {
  NoColorSpace,
  RepeatWrapping,
  SRGBColorSpace,
  Texture
} from "three";
import { SmartTextureLoader } from "@/lib/textureLoader";

function fakeLoader(textureFactory: () => Texture = () => new Texture()) {
  return {
    loadAsync: vi.fn(async () => textureFactory())
  };
}

describe("SmartTextureLoader", () => {
  it("deduplicates concurrent and repeat loads", async () => {
    const imageLoader = fakeLoader();
    const loader = new SmartTextureLoader({
      imageLoader,
      ktx2Loader: fakeLoader()
    });

    const [first, second] = await Promise.all([
      loader.load("/fabric/albedo.png", "albedo"),
      loader.load("/fabric/albedo.png", "albedo")
    ]);

    expect(first).toBe(second);
    expect(imageLoader.loadAsync).toHaveBeenCalledTimes(1);
    expect(loader.cacheSize).toBe(1);
    expect(first.colorSpace).toBe(SRGBColorSpace);
    expect(first.wrapS).toBe(RepeatWrapping);
    expect(first.wrapT).toBe(RepeatWrapping);
    expect(first.flipY).toBe(false);
  });

  it("routes KTX2 textures through the compressed loader", async () => {
    const imageLoader = fakeLoader();
    const ktx2Loader = fakeLoader();
    const loader = new SmartTextureLoader({ imageLoader, ktx2Loader });

    const texture = await loader.load(
      "https://cdn.example.com/body-normal.ktx2?version=4",
      "normal"
    );

    expect(ktx2Loader.loadAsync).toHaveBeenCalledOnce();
    expect(imageLoader.loadAsync).not.toHaveBeenCalled();
    expect(texture.colorSpace).toBe(NoColorSpace);
  });

  it("evicts only released least-recently-used textures", async () => {
    const first = new Texture();
    const second = new Texture();
    const disposeFirst = vi.spyOn(first, "dispose");
    const textures = [first, second];
    const imageLoader = {
      loadAsync: vi.fn(async (_url: string): Promise<Texture> => textures.shift()!)
    };
    const loader = new SmartTextureLoader({
      maxEntries: 1,
      imageLoader,
      ktx2Loader: fakeLoader()
    });

    await loader.acquire("/one.png", "albedo");
    loader.release("/one.png", "albedo");
    await loader.acquire("/two.png", "albedo");

    expect(disposeFirst).toHaveBeenCalledOnce();
    expect(loader.cacheSize).toBe(1);
  });

  it("does not evict a texture that still has an active reference", async () => {
    const first = new Texture();
    const second = new Texture();
    const disposeFirst = vi.spyOn(first, "dispose");
    const textures = [first, second];
    const imageLoader = {
      loadAsync: vi.fn(async (_url: string): Promise<Texture> => textures.shift()!)
    };
    const loader = new SmartTextureLoader({
      maxEntries: 1,
      imageLoader,
      ktx2Loader: fakeLoader()
    });

    await loader.acquire("/active.png", "albedo");
    await loader.acquire("/other.png", "albedo");

    expect(disposeFirst).not.toHaveBeenCalled();
    expect(loader.cacheSize).toBe(2);
  });

  it("explicitly disposes a texture and removes its cache entry", async () => {
    const texture = new Texture();
    const dispose = vi.spyOn(texture, "dispose");
    const loader = new SmartTextureLoader({
      imageLoader: fakeLoader(() => texture),
      ktx2Loader: fakeLoader()
    });
    await loader.load("/fabric/orm.png", "orm");

    loader.disposeTexture(texture);

    expect(dispose).toHaveBeenCalledOnce();
    expect(loader.cacheSize).toBe(0);
  });
});
