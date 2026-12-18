// 사내 웹 캘리 확인 화면 (/runs/{id}/calview). three.js·pdf-lib은 서버에 둔 파일(static/vendor)을 쓴다.
import * as THREE from './vendor/three/three.module.min.js';
import { OrbitControls } from './vendor/three/OrbitControls.js';
import { mountCalview } from './calview.js';

const root = document.getElementById('calview');
const fetchBuf = async (url) => {
  const res = await fetch(url, { credentials: 'same-origin' });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.arrayBuffer();
};
mountCalview({
  root, THREE, OrbitControls, PDFLib: window.PDFLib,
  label: root.dataset.label,
  pdfName: root.dataset.pdfName,
  loadData: () => fetchBuf(root.dataset.src),
  loadPdf: () => fetchBuf(root.dataset.pdf),
});
