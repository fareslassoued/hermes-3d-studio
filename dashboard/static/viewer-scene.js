// Three.js scene controller for the 3D Studio viewer.
// Imports only bare import-map specifiers so it works both standalone and
// when inlined as a data: URL module by the gateway viewer bundle.

import * as THREE from 'three';
import { STLLoader } from 'stl-loader';
import { OrbitControls } from 'orbit-controls';
import {
  cameraPresetPose,
  computeBedCenter,
  evaluateBedFit,
  getPrinterProfile,
  normalizeHexColor,
  sectionPlaneBounds,
  sectionPlaneEquation
} from 'viewer-tools';

const DEFAULT_THEME = {
  accent: 'gray',
  stroke: 'gray',
  destructive: 'gray',
  background: 'Canvas',
  card: 'Canvas',
  textPrimary: 'CanvasText',
  textSecondary: 'GrayText'
};

function resolveTheme(colors) {
  const source = colors && typeof colors === 'object' ? colors : {};
  const resolved = {};
  for (const key of Object.keys(DEFAULT_THEME)) {
    const value = source[key];
    resolved[key] =
      typeof value === 'string' && value.trim() ? value.trim() : DEFAULT_THEME[key];
  }
  return resolved;
}

function toThreeColor(value, fallback = 'gray') {
  try {
    return new THREE.Color(value || fallback);
  } catch (_err) {
    try {
      return new THREE.Color(fallback);
    } catch (_fallbackErr) {
      return new THREE.Color(0.5, 0.5, 0.5);
    }
  }
}

function base64ToArrayBuffer(base64) {
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes.buffer;
}

function decodeTypedArray(base64, Type) {
  if (typeof base64 !== 'string' || !base64) return null;
  try {
    const buffer = base64ToArrayBuffer(base64);
    const usable = buffer.byteLength - (buffer.byteLength % Type.BYTES_PER_ELEMENT);
    if (usable <= 0) return null;
    return new Type(buffer, 0, usable / Type.BYTES_PER_ELEMENT);
  } catch (_err) {
    return null;
  }
}

function bboxToBox3(bbox) {
  if (!bbox || typeof bbox !== 'object') return null;
  const min = Array.isArray(bbox.min) ? bbox.min.map(Number) : null;
  const max = Array.isArray(bbox.max) ? bbox.max.map(Number) : null;
  if (!min || !max || min.length < 3 || max.length < 3) return null;
  if (![...min.slice(0, 3), ...max.slice(0, 3)].every(Number.isFinite)) return null;
  return new THREE.Box3(
    new THREE.Vector3(min[0], min[1], min[2]),
    new THREE.Vector3(max[0], max[1], max[2])
  );
}

function boxToPlain(box) {
  if (!box || box.isEmpty()) return null;
  return {
    min: box.min.toArray(),
    max: box.max.toArray(),
    size: box.getSize(new THREE.Vector3()).toArray()
  };
}

function validBbox(bbox) {
  if (!bbox || typeof bbox !== 'object') return null;
  const box = bboxToBox3(bbox);
  if (!box) return null;
  return {
    min: box.min.toArray(),
    max: box.max.toArray(),
    size: box.getSize(new THREE.Vector3()).toArray()
  };
}

export function createViewerScene(viewportEl, callbacks = {}) {
  if (!viewportEl) throw new Error('createViewerScene requires a viewport element');
  const handlers = callbacks && typeof callbacks === 'object' ? callbacks : {};

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(45, 1, 0.01, 100000);
  camera.up.set(0, 0, 1);
  camera.position.set(28, -34, 24);

  const renderer = new THREE.WebGLRenderer({ alpha: true, antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.localClippingEnabled = true;
  viewportEl.appendChild(renderer.domElement);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.target.set(0, 0, 0);

  // Neutral studio lighting: bright in both themes so undersides read cleanly.
  const hemisphere = new THREE.HemisphereLight(0xffffff, 0xffffff, 1.25);
  hemisphere.color.set(0xffffff);
  hemisphere.groundColor.setHSL(0.66, 0.12, 0.69);
  scene.add(hemisphere);
  const directional = new THREE.DirectionalLight(0xffffff, 2.1);
  directional.color.set(0xffffff);
  directional.position.set(60, -80, 120);
  scene.add(directional);
  const fillLight = new THREE.DirectionalLight(0xffffff, 0.65);
  fillLight.color.set(0xffffff);
  fillLight.position.set(-50, 70, 40);
  scene.add(fillLight);

  const demoGroup = new THREE.Group();
  scene.add(demoGroup);
  const cubeGeometry = new THREE.BoxGeometry(14, 14, 14);
  const cubeMaterial = new THREE.MeshStandardMaterial({
    color: toThreeColor('gray'),
    metalness: 0.15,
    roughness: 0.55
  });
  const cubeMesh = new THREE.Mesh(cubeGeometry, cubeMaterial);
  demoGroup.add(cubeMesh);
  const demoEdgesGeometry = new THREE.EdgesGeometry(cubeGeometry, 30);
  const demoEdges = new THREE.LineSegments(demoEdgesGeometry, null);
  demoGroup.add(demoEdges);

  const modelGroup = new THREE.Group();
  modelGroup.visible = false;
  scene.add(modelGroup);
  const edgesGroup = new THREE.Group();
  modelGroup.add(edgesGroup);

  const bedGroup = new THREE.Group();
  scene.add(bedGroup);
  const measureGroup = new THREE.Group();
  scene.add(measureGroup);
  const sectionGuideGroup = new THREE.Group();
  scene.add(sectionGuideGroup);
  const pinGroup = new THREE.Group();
  scene.add(pinGroup);
  const clipPlane = new THREE.Plane(new THREE.Vector3(0, 0, -1), 0);

  const normalMaterial = new THREE.MeshNormalMaterial({
    side: THREE.DoubleSide,
    flatShading: false
  });
  const edgeMaterial = new THREE.LineBasicMaterial({ color: toThreeColor('gray') });
  demoEdges.material = edgeMaterial;

  const pinOpenMaterial = new THREE.MeshBasicMaterial({ color: toThreeColor('gray') });
  const pinSelectedMaterial = new THREE.MeshBasicMaterial({ color: toThreeColor('gray') });
  const pinDoneMaterial = new THREE.MeshBasicMaterial({
    color: toThreeColor('gray'),
    transparent: true,
    opacity: 0.45
  });

  const pinLayer = document.createElement('div');
  pinLayer.className = 'pin-markers';
  viewportEl.appendChild(pinLayer);

  const stlLoader = new STLLoader();
  const raycaster = new THREE.Raycaster();
  const pointerNdc = new THREE.Vector2();
  const pinTempVec = new THREE.Vector3();
  const pinCamDir = new THREE.Vector3();
  const pinProjectionVec = new THREE.Vector3();

  const state = {
    colors: resolveTheme(null),
    useNormalMaterial: false,
    edgesVisible: true,
    subMeshes: [],
    edgeEntries: [],
    hasModel: false,
    monochrome: true,
    partPalette: [],
    modelBbox: null,
    modelBboxObject: new THREE.Box3(),
    notes: [],
    selectedNoteId: null,
    pinBadges: [],
    pinSharedGeometry: null,
    pinBadgesVisible: true,
    measurement: null,
    measurementInput: null,
    measureMidpoint: null,
    pickingMode: 'orbit',
    section: null,
    bedProfile: null,
    bedBbox: null,
    disposed: false,
    rafId: null,
    pointerDownInfo: null
  };

  let grid = null;

  function disposeGroup(group) {
    if (!group) return;
    const children = group.children.slice();
    for (const child of children) {
      group.remove(child);
      if (child.geometry && typeof child.geometry.dispose === 'function') {
        child.geometry.dispose();
      }
      if (child.material) {
        const materials = Array.isArray(child.material) ? child.material : [child.material];
        for (const material of materials) {
          if (
            material &&
            material !== normalMaterial &&
            material !== edgeMaterial &&
            typeof material.dispose === 'function'
          ) {
            material.dispose();
          }
        }
      }
    }
  }

  function disposeGrid() {
    if (!grid) return;
    scene.remove(grid);
    if (grid.geometry && typeof grid.geometry.dispose === 'function') grid.geometry.dispose();
    if (grid.material) {
      const materials = Array.isArray(grid.material) ? grid.material : [grid.material];
      for (const material of materials) {
        if (material && typeof material.dispose === 'function') material.dispose();
      }
    }
    grid = null;
  }

  function rebuildGrid() {
    disposeGrid();
    const accent = toThreeColor(state.colors.accent);
    const stroke = toThreeColor(state.colors.stroke);
    grid = new THREE.GridHelper(240, 24, accent, stroke);
    grid.rotation.x = Math.PI / 2;
    grid.position.z = -0.01;
    if (grid.material) {
      const materials = Array.isArray(grid.material) ? grid.material : [grid.material];
      for (const material of materials) {
        material.transparent = true;
        material.opacity = 0.5;
      }
    }
    scene.add(grid);
    grid.visible = !bedGroup.visible;
  }

  function clearModel() {
    for (const mesh of state.subMeshes) {
      modelGroup.remove(mesh);
      if (mesh.geometry && typeof mesh.geometry.dispose === 'function') {
        mesh.geometry.dispose();
      }
      const standardMaterial = mesh.userData && mesh.userData.standardMaterial;
      if (standardMaterial && typeof standardMaterial.dispose === 'function') {
        standardMaterial.dispose();
      }
    }
    state.subMeshes = [];
    for (const entry of state.edgeEntries) {
      edgesGroup.remove(entry.line);
      if (entry.geometry && typeof entry.geometry.dispose === 'function') {
        entry.geometry.dispose();
      }
    }
    state.edgeEntries = [];
    state.partPalette = [];
    state.modelBbox = null;
    state.modelBboxObject = new THREE.Box3();
    state.hasModel = false;
  }

  function addEdgesForGeometry(geometry) {
    let edgesGeometry;
    try {
      edgesGeometry = new THREE.EdgesGeometry(geometry, 30);
    } catch (_err) {
      return;
    }
    const line = new THREE.LineSegments(edgesGeometry, edgeMaterial);
    edgesGroup.add(line);
    state.edgeEntries.push({ line, geometry: edgesGeometry });
  }

  function applyMaterialModeToMesh(mesh) {
    if (!mesh) return;
    const standardMaterial = mesh.userData && mesh.userData.standardMaterial;
    if (!standardMaterial) return;
    mesh.material = state.useNormalMaterial ? normalMaterial : standardMaterial;
  }

  function applyStandardMaterialColor(mesh) {
    const material = mesh.userData && mesh.userData.standardMaterial;
    if (!material) return;
    if (state.monochrome) {
      material.color.copy(toThreeColor(state.colors.accent));
      return;
    }
    const partHex = normalizeHexColor(mesh.userData.partColor);
    if (partHex) {
      material.color.set(partHex);
    } else {
      material.color.copy(toThreeColor(state.colors.accent));
    }
  }

  function applySectionClipping(active) {
    let materials = [];
    if (active && state.section) {
      const equation = sectionPlaneEquation(
        state.section.axis,
        state.section.positionMm,
        state.section.flipped
      );
      clipPlane.normal.set(equation.normal[0], equation.normal[1], equation.normal[2]);
      clipPlane.constant = equation.constant;
      renderer.localClippingEnabled = true;
      materials = [clipPlane];
    } else {
      materials = [];
    }
    const targets = [normalMaterial, edgeMaterial];
    for (const mesh of state.subMeshes) {
      const standardMaterial = mesh.userData && mesh.userData.standardMaterial;
      if (standardMaterial) targets.push(standardMaterial);
    }
    const seen = new Set();
    for (const material of targets) {
      if (!material || seen.has(material)) continue;
      seen.add(material);
      material.clippingPlanes = materials;
      material.needsUpdate = true;
    }
  }

  function rebuildSectionGuide() {
    disposeGroup(sectionGuideGroup);
    const section = state.section;
    if (!section || !section.active) return;
    const bbox = validBbox(section.bbox);
    if (!bbox) return;
    const min = bbox.min;
    const max = bbox.max;
    const size = [
      Math.max(max[0] - min[0], 0.1),
      Math.max(max[1] - min[1], 0.1),
      Math.max(max[2] - min[2], 0.1)
    ];
    const center = [
      (min[0] + max[0]) / 2,
      (min[1] + max[1]) / 2,
      (min[2] + max[2]) / 2
    ];
    let width = size[0];
    let height = size[1];
    let position = [center[0], center[1], section.positionMm];
    let rotation = [0, 0, 0];
    if (section.axis === 'x') {
      width = size[2];
      height = size[1];
      position = [section.positionMm, center[1], center[2]];
      rotation = [0, Math.PI / 2, 0];
    } else if (section.axis === 'y') {
      width = size[0];
      height = size[2];
      position = [center[0], section.positionMm, center[2]];
      rotation = [Math.PI / 2, 0, 0];
    }
    const accent = state.colors.accent;
    const guideGeometry = new THREE.PlaneGeometry(width, height);
    const mesh = new THREE.Mesh(
      guideGeometry,
      new THREE.MeshBasicMaterial({
        color: toThreeColor(accent),
        transparent: true,
        opacity: 0.08,
        side: THREE.DoubleSide,
        depthWrite: false,
        clippingPlanes: []
      })
    );
    mesh.position.set(position[0], position[1], position[2]);
    mesh.rotation.set(rotation[0], rotation[1], rotation[2]);
    sectionGuideGroup.add(mesh);
    const border = new THREE.LineSegments(
      new THREE.EdgesGeometry(guideGeometry),
      new THREE.LineBasicMaterial({
        color: toThreeColor(accent),
        transparent: true,
        opacity: 0.65,
        clippingPlanes: []
      })
    );
    border.position.copy(mesh.position);
    border.rotation.copy(mesh.rotation);
    sectionGuideGroup.add(border);
  }

  function rebuildBed() {
    disposeGroup(bedGroup);
    const profile =
      typeof state.bedProfile === 'string'
        ? getPrinterProfile(state.bedProfile)
        : state.bedProfile;
    if (
      !profile ||
      !Array.isArray(profile.size) ||
      profile.size.length < 2 ||
      profile.size[0] === null ||
      profile.size[1] === null
    ) {
      bedGroup.visible = false;
      if (grid) grid.visible = true;
      return;
    }
    bedGroup.visible = true;
    const bedX = Number(profile.size[0]);
    const bedY = Number(profile.size[1]);
    if (!Number.isFinite(bedX) || !Number.isFinite(bedY) || bedX <= 0 || bedY <= 0) {
      bedGroup.visible = false;
      if (grid) grid.visible = true;
      return;
    }
    if (grid) grid.visible = false;
    const accent = toThreeColor(state.colors.accent);
    const stroke = toThreeColor(state.colors.stroke);
    const bbox = validBbox(state.bedBbox);
    const fit = evaluateBedFit(bbox, profile);

    const perimeter = new THREE.LineLoop(
      new THREE.BufferGeometry().setFromPoints([
        new THREE.Vector3(-bedX / 2, -bedY / 2, 0),
        new THREE.Vector3(bedX / 2, -bedY / 2, 0),
        new THREE.Vector3(bedX / 2, bedY / 2, 0),
        new THREE.Vector3(-bedX / 2, bedY / 2, 0)
      ]),
      new THREE.LineBasicMaterial({ color: accent, transparent: true, opacity: 0.85 })
    );
    bedGroup.add(perimeter);

    const gridPositions = [];
    const divisions = 10;
    for (let index = 1; index < divisions; index += 1) {
      const x = -bedX / 2 + (bedX * index) / divisions;
      gridPositions.push(x, -bedY / 2, 0, x, bedY / 2, 0);
      const y = -bedY / 2 + (bedY * index) / divisions;
      gridPositions.push(-bedX / 2, y, 0, bedX / 2, y, 0);
    }
    const gridGeometry = new THREE.BufferGeometry();
    gridGeometry.setAttribute(
      'position',
      new THREE.Float32BufferAttribute(gridPositions, 3)
    );
    bedGroup.add(
      new THREE.LineSegments(
        gridGeometry,
        new THREE.LineBasicMaterial({ color: stroke, transparent: true, opacity: 0.35 })
      )
    );

    const arm = Math.min(bedX, bedY) * 0.08;
    const crossGeometry = new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(-arm, 0, 0),
      new THREE.Vector3(arm, 0, 0),
      new THREE.Vector3(0, -arm, 0),
      new THREE.Vector3(0, arm, 0)
    ]);
    bedGroup.add(
      new THREE.LineSegments(
        crossGeometry,
        new THREE.LineBasicMaterial({ color: stroke, transparent: true, opacity: 0.55 })
      )
    );
    const center = fit.bedCenter || computeBedCenter(bbox, profile);
    bedGroup.position.set(center[0], center[1], -0.02);
  }

  function getActiveBboxPlain() {
    if (state.hasModel && modelGroup.visible && state.modelBbox) {
      return state.modelBbox;
    }
    const demoBox = new THREE.Box3().setFromObject(demoGroup);
    return boxToPlain(demoBox);
  }

  function applyCameraPose(pose) {
    if (!pose) return;
    camera.position.set(pose.position[0], pose.position[1], pose.position[2]);
    camera.near = pose.near;
    camera.far = pose.far;
    camera.updateProjectionMatrix();
    controls.target.set(pose.target[0], pose.target[1], pose.target[2]);
    controls.update();
  }

  function fitView(bbox) {
    const target = validBbox(bbox) || getActiveBboxPlain();
    if (!target) return;
    applyCameraPose(cameraPresetPose(target, 'iso'));
  }

  function setCameraPreset(preset, bbox) {
    const target = validBbox(bbox) || getActiveBboxPlain();
    if (!target) return;
    applyCameraPose(cameraPresetPose(target, preset));
  }

  function currentPinRadius() {
    let sphereRadius = 0;
    if (state.modelBboxObject && !state.modelBboxObject.isEmpty()) {
      const sphere = new THREE.Sphere();
      state.modelBboxObject.getBoundingSphere(sphere);
      if (Number.isFinite(sphere.radius) && sphere.radius > 0) {
        sphereRadius = sphere.radius;
      }
    }
    const scale = sphereRadius > 0 ? sphereRadius : 10;
    return Math.max(scale * 0.03, 0.08);
  }

  function modelPointToWorld(point) {
    return new THREE.Vector3(Number(point[0]) || 0, Number(point[1]) || 0, Number(point[2]) || 0);
  }

  function worldPointToModel(point) {
    return new THREE.Vector3(point.x, point.y, point.z);
  }

  function clearPinMarkers() {
    const children = pinGroup.children.slice();
    for (const child of children) {
      pinGroup.remove(child);
    }
    if (state.pinSharedGeometry) {
      state.pinSharedGeometry.dispose();
      state.pinSharedGeometry = null;
    }
    pinLayer.textContent = '';
    state.pinBadges = [];
  }

  function refreshPins() {
    clearPinMarkers();
    if (!state.hasModel || !modelGroup.visible || state.subMeshes.length === 0) {
      return;
    }
    const notes = Array.isArray(state.notes) ? state.notes : [];
    if (notes.length === 0) return;
    const validNotes = [];
    notes.forEach((note, index) => {
      if (!note || typeof note !== 'object') return;
      if (!Array.isArray(note.point) || note.point.length < 3) return;
      const values = note.point.slice(0, 3).map(Number);
      if (!values.every(Number.isFinite)) return;
      validNotes.push({ note, index, values });
    });
    if (validNotes.length === 0) return;
    state.pinSharedGeometry = new THREE.SphereGeometry(currentPinRadius(), 16, 12);
    for (const { note, index, values } of validNotes) {
      const world = modelPointToWorld(values);
      const selected = Boolean(note.id && note.id === state.selectedNoteId);
      const done = Boolean(note.done);
      const material = done
        ? pinDoneMaterial
        : selected
          ? pinSelectedMaterial
          : pinOpenMaterial;
      const mesh = new THREE.Mesh(state.pinSharedGeometry, material);
      mesh.position.copy(world);
      mesh.userData.noteId = note.id || '';
      mesh.userData.done = done;
      mesh.scale.setScalar(selected ? 1.3 : 1);
      pinGroup.add(mesh);
      const badge = document.createElement('button');
      badge.type = 'button';
      badge.className = 'pin-badge';
      if (selected) badge.classList.add('selected');
      if (done) badge.classList.add('done');
      badge.textContent = String(index + 1);
      badge.title = typeof note.text === 'string' ? note.text : '';
      badge.addEventListener('click', event => {
        event.stopPropagation();
        if (typeof handlers.onPinClick === 'function') {
          handlers.onPinClick(note.id || '');
        }
      });
      pinLayer.appendChild(badge);
      state.pinBadges.push({
        el: badge,
        noteId: note.id || '',
        done,
        world
      });
    }
    projectPins(viewportEl.clientWidth, viewportEl.clientHeight);
  }

  function projectPins(viewportWidth, viewportHeight) {
    if (state.pinBadges.length === 0) return [];
    const width = Math.max(1, Number(viewportWidth) || viewportEl.clientWidth || 1);
    const height = Math.max(1, Number(viewportHeight) || viewportEl.clientHeight || 1);
    if (!state.pinBadgesVisible) {
      for (const entry of state.pinBadges) entry.el.classList.add('hidden');
      return [];
    }
    camera.getWorldDirection(pinCamDir);
    const projected = [];
    for (const entry of state.pinBadges) {
      pinTempVec.copy(entry.world).sub(camera.position);
      const inFront = pinTempVec.dot(pinCamDir) > 0;
      pinTempVec.copy(entry.world).project(camera);
      const visible =
        inFront &&
        pinTempVec.z >= -1 &&
        pinTempVec.z <= 1 &&
        Math.abs(pinTempVec.x) <= 1.05 &&
        Math.abs(pinTempVec.y) <= 1.05;
      if (!visible) {
        entry.el.classList.add('hidden');
      } else {
        const x = (pinTempVec.x * 0.5 + 0.5) * width;
        const y = (-pinTempVec.y * 0.5 + 0.5) * height;
        entry.el.classList.remove('hidden');
        entry.el.style.left = `${x}px`;
        entry.el.style.top = `${y}px`;
        entry.screen = { x, y, visible: true };
      }
      projected.push({
        noteId: entry.noteId,
        done: entry.done,
        screen: visible
          ? {
              x: (pinTempVec.x * 0.5 + 0.5) * width,
              y: (-pinTempVec.y * 0.5 + 0.5) * height,
              visible: true
            }
          : { x: 0, y: 0, visible: false }
      });
    }
    return projected;
  }

  function setPinBadgesVisible(visible) {
    state.pinBadgesVisible = Boolean(visible);
    if (!state.pinBadgesVisible) {
      for (const entry of state.pinBadges) entry.el.classList.add('hidden');
    } else {
      projectPins(viewportEl.clientWidth, viewportEl.clientHeight);
    }
  }

  function setPins(notes, selectedId) {
    state.notes = Array.isArray(notes) ? notes : [];
    state.selectedNoteId = typeof selectedId === 'string' && selectedId ? selectedId : null;
    refreshPins();
  }

  function clearMeasurementGroup() {
    disposeGroup(measureGroup);
  }

  function projectModelPoint(point, viewportWidth, viewportHeight) {
    if (!point) return { x: 0, y: 0, visible: false, ndc: { x: 0, y: 0, z: 0 } };
    const vec =
      point instanceof THREE.Vector3
        ? point.clone()
        : new THREE.Vector3(
            Number(point[0]) || 0,
            Number(point[1]) || 0,
            Number(point[2]) || 0
          );
    camera.updateMatrixWorld();
    camera.getWorldDirection(pinCamDir);
    pinProjectionVec.copy(vec).sub(camera.position);
    const inFront = pinProjectionVec.dot(pinCamDir) > 0;
    vec.project(camera);
    const width = Math.max(1, Number(viewportWidth) || viewportEl.clientWidth || 1);
    const height = Math.max(1, Number(viewportHeight) || viewportEl.clientHeight || 1);
    const visible =
      inFront &&
      vec.z >= -1 &&
      vec.z <= 1 &&
      Math.abs(vec.x) <= 1.05 &&
      Math.abs(vec.y) <= 1.05;
    return {
      x: (vec.x * 0.5 + 0.5) * width,
      y: (-vec.y * 0.5 + 0.5) * height,
      visible,
      ndc: { x: vec.x, y: vec.y, z: vec.z }
    };
  }

  function setMeasurement(measurement) {
    clearMeasurementGroup();
    state.measurement = null;
    state.measurementInput = null;
    state.measureMidpoint = null;
    if (!measurement || typeof measurement !== 'object') {
      return null;
    }
    const rawPoints = [];
    if (Array.isArray(measurement.points)) {
      for (const point of measurement.points) rawPoints.push(point);
    } else {
      if (measurement.p1) rawPoints.push(measurement.p1);
      if (measurement.p2) rawPoints.push(measurement.p2);
    }
    const points = [];
    for (const raw of rawPoints) {
      if (!raw) continue;
      const values = Array.isArray(raw)
        ? raw.slice(0, 3).map(Number)
        : typeof raw === 'object' && typeof raw.toArray === 'function'
          ? raw.toArray().slice(0, 3).map(Number)
          : null;
      if (!values || values.length < 3 || !values.every(Number.isFinite)) continue;
      points.push(new THREE.Vector3(values[0], values[1], values[2]));
    }
    if (points.length === 0) return null;
    const accent = toThreeColor(state.colors.accent);
    const radius = Math.max(currentPinRadius() * 0.85, 0.05);
    for (const point of points) {
      const mesh = new THREE.Mesh(
        new THREE.SphereGeometry(points.length > 1 ? radius * 1.1 : radius, 16, 12),
        new THREE.MeshBasicMaterial({
          color: accent,
          depthTest: false,
          depthWrite: false
        })
      );
      mesh.position.copy(point);
      mesh.renderOrder = 999;
      measureGroup.add(mesh);
    }
    if (points.length >= 2) {
      const lineGeometry = new THREE.BufferGeometry().setFromPoints([points[0], points[1]]);
      const line = new THREE.Line(
        lineGeometry,
        new THREE.LineBasicMaterial({
          color: accent,
          depthTest: false,
          depthWrite: false,
          transparent: true
        })
      );
      line.renderOrder = 999;
      measureGroup.add(line);
    }
    let midpoint = points[0].clone();
    if (points.length >= 2) {
      midpoint = points[0].clone().add(points[1]).multiplyScalar(0.5);
    }
    if (
      Array.isArray(measurement.midpoint) &&
      measurement.midpoint.length >= 3 &&
      measurement.midpoint.slice(0, 3).every(value => Number.isFinite(Number(value)))
    ) {
      midpoint = new THREE.Vector3(
        Number(measurement.midpoint[0]),
        Number(measurement.midpoint[1]),
        Number(measurement.midpoint[2])
      );
    }
    state.measurement = {
      points: points.map(point => point.toArray()),
      midpoint: midpoint.toArray()
    };
    state.measurementInput = measurement;
    state.measureMidpoint = midpoint;
    const screen = projectModelPoint(
      midpoint.toArray(),
      viewportEl.clientWidth,
      viewportEl.clientHeight
    );
    return {
      points: state.measurement.points,
      midpoint: state.measurement.midpoint,
      screen
    };
  }

  function loadModel(params = {}) {
    const data = params && typeof params === 'object' ? params : {};
    clearModel();
    state.monochrome = data.monochrome !== false;
    const accent = toThreeColor(state.colors.accent);
    const previewParts = Array.isArray(data.previewParts) ? data.previewParts : [];
    let built = false;

    if (previewParts.length > 0) {
      for (const part of previewParts) {
        if (!part || typeof part !== 'object') continue;
        const positions = decodeTypedArray(part.positions_b64, Float32Array);
        const indices = decodeTypedArray(part.indices_b64, Uint32Array);
        if (!positions || !indices || positions.length < 9 || indices.length < 3) continue;
        try {
          const geometry = new THREE.BufferGeometry();
          geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
          geometry.setIndex(new THREE.BufferAttribute(indices, 1));
          geometry.computeVertexNormals();
          geometry.computeBoundingBox();
          geometry.computeBoundingSphere();
          const partHex = normalizeHexColor(part.color);
          const materialColor = state.monochrome
            ? accent.clone()
            : partHex
              ? toThreeColor(partHex)
              : accent.clone();
          const material = new THREE.MeshStandardMaterial({
            color: materialColor,
            metalness: 0.12,
            roughness: 0.55,
            side: THREE.DoubleSide,
            flatShading: true
          });
          const mesh = new THREE.Mesh(
            geometry,
            state.useNormalMaterial ? normalMaterial : material
          );
          mesh.userData.standardMaterial = material;
          mesh.userData.partColor = partHex;
          mesh.userData.isModelMesh = true;
          mesh.userData.partName = typeof part.name === 'string' ? part.name : '';
          modelGroup.add(mesh);
          state.subMeshes.push(mesh);
          addEdgesForGeometry(geometry);
          if (geometry.boundingBox && !geometry.boundingBox.isEmpty()) {
            state.modelBboxObject.union(geometry.boundingBox);
          }
          state.partPalette.push({
            name: typeof part.name === 'string' ? part.name : '',
            color: partHex || (typeof part.color === 'string' ? part.color : null),
            filament: part.filament,
            triangles: part.triangles,
            area: part.area
          });
          built = true;
        } catch (_err) {
          // Skip malformed preview part and keep trying the remaining parts.
        }
      }
    }

    if (!built && typeof data.stlBase64 === 'string' && data.stlBase64) {
      const buffer = base64ToArrayBuffer(data.stlBase64);
      const geometry = stlLoader.parse(buffer);
      geometry.computeVertexNormals();
      geometry.computeBoundingBox();
      geometry.computeBoundingSphere();
      const material = new THREE.MeshStandardMaterial({
        color: accent.clone(),
        metalness: 0.12,
        roughness: 0.55,
        side: THREE.DoubleSide
      });
      const mesh = new THREE.Mesh(
        geometry,
        state.useNormalMaterial ? normalMaterial : material
      );
      mesh.userData.standardMaterial = material;
      mesh.userData.partColor = null;
      mesh.userData.isModelMesh = true;
      modelGroup.add(mesh);
      state.subMeshes.push(mesh);
      addEdgesForGeometry(geometry);
      if (geometry.boundingBox && !geometry.boundingBox.isEmpty()) {
        state.modelBboxObject.union(geometry.boundingBox);
      }
      built = true;
    }

    if (!built) {
      modelGroup.visible = false;
      demoGroup.visible = true;
      state.hasModel = false;
      refreshPins();
      throw new Error('No model geometry available');
    }

    if (state.modelBboxObject.isEmpty()) {
      const fallback = bboxToBox3(data.bbox);
      if (fallback) state.modelBboxObject = fallback;
    }
    state.modelBbox = boxToPlain(state.modelBboxObject);
    modelGroup.visible = true;
    demoGroup.visible = false;
    state.hasModel = true;
    edgesGroup.visible = state.edgesVisible;
    demoEdges.visible = state.edgesVisible;
    applySectionClipping(Boolean(state.section && state.section.active));
    refreshPins();
    if (data.autoFrame) fitView(state.modelBbox);
    return state.modelBbox;
  }

  function showDemoCube() {
    clearModel();
    modelGroup.visible = false;
    demoGroup.visible = true;
    state.hasModel = false;
    state.modelBbox = null;
    refreshPins();
  }

  function setMaterialMode(mode) {
    state.useNormalMaterial = mode === 'normal';
    for (const mesh of state.subMeshes) {
      applyMaterialModeToMesh(mesh);
    }
    if (cubeMesh) {
      cubeMesh.material = state.useNormalMaterial ? normalMaterial : cubeMaterial;
    }
  }

  function setEdgesVisible(visible) {
    state.edgesVisible = Boolean(visible);
    edgesGroup.visible = state.edgesVisible;
    demoEdges.visible = state.edgesVisible;
  }

  function setBuildPlate(profile, bbox) {
    state.bedProfile = profile || null;
    state.bedBbox = bbox || null;
    rebuildBed();
  }

  function setSectionPlane(params = {}) {
    const data = params && typeof params === 'object' ? params : {};
    const active = Boolean(data.active);
    const axis =
      data.axis === 'x' || data.axis === 'y' || data.axis === 'z' ? data.axis : 'z';
    const positionValue = Number(data.positionMm);
    const positionMm = Number.isFinite(positionValue) ? positionValue : 0;
    const bbox = validBbox(data.bbox) || state.modelBbox || null;
    state.section = {
      active,
      axis,
      positionMm,
      flipped: Boolean(data.flipped),
      bbox
    };
    applySectionClipping(active);
    rebuildSectionGuide();
  }

  function applyTheme(colors) {
    state.colors = resolveTheme(colors);
    const accent = toThreeColor(state.colors.accent);
    const stroke = toThreeColor(state.colors.stroke);
    const destructive = toThreeColor(state.colors.destructive);
    const muted = toThreeColor(state.colors.textSecondary || state.colors.stroke);
    cubeMaterial.color.copy(accent);
    edgeMaterial.color.copy(stroke);
    pinOpenMaterial.color.copy(accent);
    pinSelectedMaterial.color.copy(destructive);
    pinDoneMaterial.color.copy(muted);
    pinDoneMaterial.transparent = true;
    pinDoneMaterial.opacity = 0.45;
    for (const mesh of state.subMeshes) {
      applyStandardMaterialColor(mesh);
    }
    rebuildGrid();
    rebuildBed();
    rebuildSectionGuide();
    if (state.measurementInput) {
      const measurement = state.measurementInput;
      setMeasurement(measurement);
    }
  }

  function setPickingMode(mode) {
    if (mode === 'pin' || mode === 'measure') {
      state.pickingMode = mode;
    } else {
      state.pickingMode = 'orbit';
    }
  }

  function handlePointerDown(event) {
    if (event.button !== 0) {
      state.pointerDownInfo = null;
      return;
    }
    state.pointerDownInfo = {
      x: event.clientX,
      y: event.clientY,
      shiftKey: Boolean(event.shiftKey)
    };
  }

  function handlePointerUp(event) {
    if (!state.pointerDownInfo || event.button !== 0) {
      state.pointerDownInfo = null;
      return;
    }
    const info = state.pointerDownInfo;
    state.pointerDownInfo = null;
    const wasShift = info.shiftKey || Boolean(event.shiftKey);
    const distance = Math.hypot(event.clientX - info.x, event.clientY - info.y);
    if (distance > 5) return;
    const rect = renderer.domElement.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    pointerNdc.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
    pointerNdc.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
    raycaster.setFromCamera(pointerNdc, camera);

    if (pinGroup.children.length > 0) {
      const pinHits = raycaster.intersectObjects(pinGroup.children, false);
      if (pinHits.length > 0) {
        const noteId = pinHits[0].object.userData && pinHits[0].object.userData.noteId;
        if (noteId && typeof handlers.onPinClick === 'function') {
          handlers.onPinClick(noteId);
          return;
        }
      }
    }

    if (state.pickingMode === 'orbit' && !wasShift) return;
    if (!state.hasModel || state.subMeshes.length === 0) return;
    const rawHits = raycaster
      .intersectObjects(modelGroup.children, true)
      .filter(hit => hit.object && hit.object.isMesh && hit.object.userData && hit.object.userData.isModelMesh);
    const hits =
      state.section && state.section.active
        ? rawHits.filter(hit => clipPlane.distanceToPoint(hit.point) >= -1e-4)
        : rawHits;
    if (hits.length === 0) return;
    const modelPoint = worldPointToModel(hits[0].point).toArray();
    if (typeof handlers.onSurfaceHit === 'function') {
      handlers.onSurfaceHit({
        point: modelPoint,
        mode: wasShift ? 'pin' : state.pickingMode,
        shiftKey: wasShift
      });
    }
  }

  function handleDoubleClick() {
    fitView();
  }

  function resize() {
    if (state.disposed) return;
    const width = Math.max(1, viewportEl.clientWidth || 1);
    const height = Math.max(1, viewportEl.clientHeight || 1);
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  }

  function snapshotPng(bgColor) {
    renderer.render(scene, camera);
    const source = renderer.domElement;
    const output = document.createElement('canvas');
    output.width = source.width;
    output.height = source.height;
    const context = output.getContext('2d');
    if (!context) return null;
    context.fillStyle =
      typeof bgColor === 'string' && bgColor.trim()
        ? bgColor
        : state.colors.background || 'Canvas';
    context.fillRect(0, 0, output.width, output.height);
    context.drawImage(source, 0, 0);
    try {
      return output.toDataURL('image/png');
    } catch (_err) {
      return null;
    }
  }

  const clock = new THREE.Clock();

  function animate() {
    if (state.disposed) return;
    state.rafId = requestAnimationFrame(animate);
    const delta = Math.min(clock.getDelta(), 0.05);
    if (demoGroup.visible) {
      demoGroup.rotation.z += delta * 0.55;
      demoGroup.rotation.y += delta * 0.25;
    }
    controls.update();
    renderer.render(scene, camera);
    projectPins(viewportEl.clientWidth, viewportEl.clientHeight);
  }

  function dispose() {
    if (state.disposed) return;
    state.disposed = true;
    if (state.rafId !== null) {
      cancelAnimationFrame(state.rafId);
      state.rafId = null;
    }
    renderer.domElement.removeEventListener('pointerdown', handlePointerDown);
    renderer.domElement.removeEventListener('pointerup', handlePointerUp);
    renderer.domElement.removeEventListener('dblclick', handleDoubleClick);
    clearModel();
    clearPinMarkers();
    disposeGroup(bedGroup);
    disposeGroup(measureGroup);
    disposeGroup(sectionGuideGroup);
    disposeGroup(pinGroup);
    disposeGroup(demoGroup);
    cubeGeometry.dispose();
    cubeMaterial.dispose();
    demoEdgesGeometry.dispose();
    normalMaterial.dispose();
    edgeMaterial.dispose();
    pinOpenMaterial.dispose();
    pinSelectedMaterial.dispose();
    pinDoneMaterial.dispose();
    disposeGrid();
    controls.dispose();
    renderer.dispose();
    if (renderer.domElement.parentNode === viewportEl) {
      viewportEl.removeChild(renderer.domElement);
    }
    if (pinLayer.parentNode === viewportEl) {
      viewportEl.removeChild(pinLayer);
    }
  }

  renderer.domElement.addEventListener('pointerdown', handlePointerDown);
  renderer.domElement.addEventListener('pointerup', handlePointerUp);
  renderer.domElement.addEventListener('dblclick', handleDoubleClick);

  rebuildGrid();
  applyTheme(state.colors);
  resize();
  animate();

  return {
    loadModel,
    showDemoCube,
    setMaterialMode,
    setEdgesVisible,
    setBuildPlate,
    setCameraPreset,
    fitView,
    setSectionPlane,
    setPins,
    setPinBadgesVisible,
    projectPins,
    projectModelPoint,
    setMeasurement,
    setPickingMode,
    applyTheme,
    resize,
    snapshotPng,
    dispose,
    isModelVisible: () => Boolean(state.hasModel && modelGroup.visible),
    getBoundingBox: () => getActiveBboxPlain(),
    getPalette: () => state.partPalette.slice(),
    getThemeColors: () => ({ ...state.colors }),
    sectionPlaneBounds
  };
}
