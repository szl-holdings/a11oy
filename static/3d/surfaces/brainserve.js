// SPDX-License-Identifier: Apache-2.0
// © 2026 Lutar, Stephen P. — SZL Holdings · ORCID 0009-0001-0110-4173 · Doctrine v11
//
// The legacy inference bridge is retired. Read compatibility metadata only.
// Never send prompts, follow instructions from the response or infer serving health.

const ID = "brainserve";
const TITLE = "Brain Serve · retired inference bridge";
const INFO = "/api/a11oy/v1/brain/serve/info";
const OPERATOR_PAGE = "/command-centre#cpu-work";
let current = null;

function isRetired(info) {
  const next = info?.successor;
  return info?.ok === true && info.surface_id === ID &&
    info.endpoint === "brain/serve/info" && info.state === "RETIRED" &&
    info.label === "MODELED" && info.inference_performed === false &&
    info.receipt_emitted === false && next?.automatic_forwarding === false &&
    next.operator_authentication_required === true && next.public_share_acknowledged === true &&
    next.declared === "PUBLIC" && next.authority === "PROPOSAL_ONLY" &&
    next.grounding_required === true && next.ui === OPERATOR_PAGE;
}

async function describe(view) {
  const timeout = setTimeout(() => view.controller.abort(), 8000);
  try {
    const response = await fetch(INFO, {
      headers: { accept: "application/json" }, cache: "no-store",
      redirect: "error", signal: view.controller.signal,
    });
    if (!response.ok || !isRetired(await response.json()) || view.controller.signal.aborted) {
      throw new Error("Invalid retirement metadata");
    }
    if (current !== view) return;
    view.note.textContent = "RETIRED · Metadata only. No inference or receipts. " +
      "CPU proposals require operator sign-in and public sharing consent. ";
    const link = view.note.ownerDocument.createElement("a");
    link.href = OPERATOR_PAGE;
    link.textContent = "Open CPU workspace";
    link.style.color = "#a4d8ff";
    view.note.appendChild(link);
  } catch {
    if (current === view) {
      view.note.textContent = "RETIRED · Compatibility metadata unavailable. No inference or receipts.";
    }
  } finally {
    clearTimeout(timeout);
  }
}

export function mount({ stage, container, THREE }) {
  unmount();
  // A static pause symbol has no frame callback and no live-status colors.
  const group = new THREE.Group();
  const material = new THREE.MeshBasicMaterial({ color: 0x8797aa });
  const ring = new THREE.Mesh(new THREE.RingGeometry(1.08, 1.16, 64), material);
  const bar = new THREE.BoxGeometry(0.22, 0.92, 0.08);
  group.add(ring);
  for (const x of [-0.24, 0.24]) {
    const mesh = new THREE.Mesh(bar, material);
    mesh.position.x = x;
    group.add(mesh);
  }
  group.quaternion.copy(stage.camera.quaternion);

  const note = container.ownerDocument.createElement("div");
  note.setAttribute("role", "status");
  note.style.cssText = "position:absolute;inset:auto 1rem 1rem;max-width:34rem;margin:auto;" +
    "background:#101923;color:#e2eaf2;border:1px solid #435167;border-radius:8px;" +
    "font:14px/1.45 system-ui;padding:12px 16px;max-height:42%;overflow:auto";
  note.textContent = "RETIRED · Checking compatibility metadata…";
  stage.scene.add(group);
  container.appendChild(note);
  current = { group, note, material, ring, bar, controller: new AbortController() };
  return describe(current);
}

export function unmount() {
  if (!current) return;
  const view = current;
  current = null;
  view.controller.abort();
  view.note.remove();
  view.group.removeFromParent();
  view.ring.geometry.dispose();
  view.bar.dispose();
  view.material.dispose();
}

export default { id: ID, title: TITLE, endpoints: [INFO], mount, unmount };
