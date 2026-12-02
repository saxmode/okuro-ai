// <!-- AGENT_HEADER
// role: code
// purpose: okuro-flow node media — the icon decorator (node.data.icon, an
//   icon-library id) and the screenshot thumbnail + lightbox (node.data.images,
//   refs into okuro's artifact image store). ONE module every renderer reads:
//   the canvas node, the gallery thumbnail, the prism embed.
// index: useIconUri | NodeIcon | SvgIcon | SvgNodeMedia | NodeShots
//   (the pure refs half: node-media-refs.ts; the lightbox is okuro's own)
// AGENT_HEADER_END -->
/**
 * The contract (backend: src/okuro/flow_designer/media.py):
 *
 *   node.data.icon   = "<icon-library uuid>"
 *   node.data.images = [{ id: "<16-hex image id>", caption?: string }]
 *
 * An icon is drawn as a SILHOUETTE (CSS mask) in the colour the caller passes —
 * the node's palette slot, or the ink on a coloured header — so a multicolour
 * library icon still reads as part of the node and follows the kit.
 *
 * A screenshot is a fixed-height thumbnail: its height is a constant the
 * server's auto-layout (layout.py THUMB_H) adds to the node, so an image can
 * never change a node's size after the layout placed it.
 */
import React from "react";

import { iconUri, imageSrc, knownIconUri, nodeIcon, nodeImages, type NodeImageRef } from "./node-media-refs";

// okuro's lightbox, loaded on the first click only (it pulls the Produce
// previews, which have no place on the canvas's first paint)
const PictureSetLightbox = React.lazy(() =>
  import("@/components/produce/compare-lightbox").then((m) => ({ default: m.PictureSetLightbox })),
);

function useIconUri(id: string | null): string | null {
  // keyed by id, so a node whose icon changes never shows the previous one
  const [got, setGot] = React.useState<{ id: string; uri: string | null } | null>(null);
  React.useEffect(() => {
    if (!id || knownIconUri(id) !== undefined) return;
    let live = true;
    void iconUri(id).then((uri) => live && setGot({ id, uri }));
    return () => {
      live = false;
    };
  }, [id]);
  if (!id) return null;
  const known = knownIconUri(id);
  if (known !== undefined) return known;
  return got && got.id === id ? got.uri : null;
}

/** The icon decorator: a silhouette of the library icon in `color`. */
export function NodeIcon({ id, color, size = 14, title }: { id: string | null; color: string; size?: number; title?: string }) {
  const uri = useIconUri(id);
  if (!id) return null;
  const mask = uri ? `url("${uri}") center / contain no-repeat` : undefined;
  return (
    <span
      className="fd-icon"
      data-icon={id}
      role="img"
      aria-label={title || "icon"}
      style={{
        width: size,
        height: size,
        background: uri ? color : "transparent",
        WebkitMask: mask,
        mask,
      }}
    />
  );
}

/** The same silhouette inside an <svg> (gallery thumbnail, prism embed). */
export function SvgIcon({ id, x, y, size, color }: { id: string; x: number; y: number; size: number; color: string }) {
  const uri = useIconUri(id);
  const mid = React.useId().replace(/:/g, "");
  if (!uri) return null;
  return (
    <g data-icon={id}>
      <mask id={"fdi" + mid} style={{ maskType: "alpha" }} maskUnits="userSpaceOnUse" x={x} y={y} width={size} height={size}>
        <image href={uri} x={x} y={y} width={size} height={size} />
      </mask>
      <rect x={x} y={y} width={size} height={size} fill={color} mask={`url(#fdi${mid})`} />
    </g>
  );
}

/** A node's icon + first screenshot inside an <svg> box (x, y, w, h in graph
 *  units) — the static renderers' version of the card: icon in the top-left
 *  corner, screenshot across the lower half, clipped to the box. Returns null
 *  for a node with neither, so a renderer can call it for every node. */
export function SvgNodeMedia({ data, x, y, w, h, iconColor }: { data: unknown; x: number; y: number; w: number; h: number; iconColor: string }) {
  const icon = nodeIcon(data);
  const first = nodeImages(data)[0];
  const cid = "fdc" + React.useId().replace(/:/g, "");
  const [broken, setBroken] = React.useState(false);
  if (!icon && !first) return null;
  const pad = Math.min(w, h) * 0.08;
  const isz = Math.max(6, Math.min(w, h) * 0.22);
  const iy = y + h * 0.48;
  const ih = h - (iy - y) - pad;
  return (
    <g className="fd-svg-media">
      {icon && <SvgIcon id={icon} x={x + pad} y={y + pad} size={isz} color={iconColor} />}
      {first && !broken && ih > 4 && (
        <>
          <clipPath id={cid}>
            <rect x={x + pad} y={iy} width={w - 2 * pad} height={ih} rx={pad / 2} />
          </clipPath>
          <image
            href={imageSrc(first.id)}
            x={x + pad}
            y={iy}
            width={w - 2 * pad}
            height={ih}
            preserveAspectRatio="xMidYMin slice"
            clipPath={`url(#${cid})`}
            onError={() => setBroken(true)}
          />
        </>
      )}
    </g>
  );
}

/** First screenshot as a fixed-height thumbnail (+N when there are more);
 *  a click opens every screenshot with its caption. Draws nothing without one. */
export function NodeShots({ images, className }: { images: NodeImageRef[]; className?: string }) {
  const [open, setOpen] = React.useState(false);
  const [broken, setBroken] = React.useState(false);
  const first = images[0];
  if (!first) return null;
  const more = images.length - 1;
  const label = images.length === 1 ? "Open screenshot" : `Open ${images.length} screenshots`;
  return (
    <>
      <button
        type="button"
        className={"fd-shots nodrag nopan" + (className ? " " + className : "")}
        // part of its node, which okuro reaches through "ui:flow.nodes"
        data-okuro-skip
        title={first.caption || label}
        aria-label={label}
        data-testid="fd-shots"
        onClick={(e) => {
          e.stopPropagation();
          setOpen(true);
        }}
        onDoubleClick={(e) => e.stopPropagation()}
        onPointerDown={(e) => e.stopPropagation()}
      >
        {broken ? (
          <span className="fd-shots-missing">screenshot unavailable</span>
        ) : (
          <img src={imageSrc(first.id)} alt={first.caption || ""} loading="lazy" draggable={false} onError={() => setBroken(true)} />
        )}
        {more > 0 && <span className="fd-shots-count">+{more}</span>}
      </button>
      {open && (
        // okuro's ONE lightbox (owner rule 0299d57f): every screenshot of the
        // node as the set, full size, captions as their names
        <React.Suspense fallback={null}>
          <PictureSetLightbox
            pictures={images.map((im, i) => ({ src: imageSrc(im.id), name: im.caption || `Screenshot ${i + 1}` }))}
            start={0}
            onClose={() => setOpen(false)}
          />
        </React.Suspense>
      )}
    </>
  );
}
