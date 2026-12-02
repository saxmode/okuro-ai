/**
 * A DESIGN SYSTEM AS A FILE — export and import (the owner, 2026-09-26: "i need
 * to be able to export and import design systems").
 *
 * THE FILE IS THE WHOLE BRAND, NEVER THE STORE'S DIFF. The kit store keeps
 * user kits as a sparse diff against okuro-ds; a file carrying that diff would
 * mean something different on an instance whose okuro-ds has moved on. The
 * brand `GET /kits/{id}` returns is already complete (`model_dump`), and that
 * is what goes in the file.
 *
 * NOTHING HERE VALIDATES THE BRAND. `POST /kits` runs the engine's own schema
 * and answers with the addressed error; a second, client-side validator would
 * be a second authority that drifts. This module only finds the brand in the
 * file and says so plainly when there is none.
 */
import type { BrandJson } from "@/components/design-engine/types";

export const KIT_FILE_FORMAT = "okuro-design-system";
export const KIT_FILE_VERSION = 1;

export interface KitFile {
  format: typeof KIT_FILE_FORMAT;
  version: number;
  exported_at: string;
  brand: BrandJson;
}

export function kitFileName(id: string): string {
  return `${id}.okuro-ds.json`;
}

export function toKitFile(brand: BrandJson, now: Date = new Date()): string {
  const file: KitFile = {
    format: KIT_FILE_FORMAT,
    version: KIT_FILE_VERSION,
    exported_at: now.toISOString(),
    brand,
  };
  return `${JSON.stringify(file, null, 2)}\n`;
}

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/**
 * THE BRAND IN A FILE, from any of the three shapes a person is likely to hold:
 * this module's own export, the `{ brand }` body the API returns for a kit, or
 * a bare brand. Throws an Error whose message is the sentence to show.
 */
export function parseKitFile(text: string): BrandJson {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    throw new Error("This file is not JSON, so it is not a design system export.");
  }
  if (!isObject(data)) throw new Error("This file does not contain a design system.");
  if ("format" in data && data.format !== KIT_FILE_FORMAT) {
    throw new Error(`This file is a "${String(data.format)}" export, not a design system.`);
  }
  if (typeof data.version === "number" && data.version > KIT_FILE_VERSION) {
    throw new Error(
      `This file was exported by a newer okuro (format version ${data.version}); this one reads up to ${KIT_FILE_VERSION}.`,
    );
  }
  const brand = isObject(data.brand) ? data.brand : data;
  if (typeof brand.id !== "string" || !brand.id.trim() || !isObject(brand.font)) {
    throw new Error("This file does not contain a design system: no id or no font block.");
  }
  return brand as unknown as BrandJson;
}

/** Hand the file to the browser as a download. */
export function downloadKit(brand: BrandJson): void {
  const blob = new Blob([toKitFile(brand)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = kitFileName(brand.id);
  document.body.appendChild(a);
  a.click();
  a.remove();
  // Revoked on the next task: some engines start the download asynchronously.
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}
