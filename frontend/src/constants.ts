/**
 * Single shared media extension definitions used across filtering, grid cards, and table rows.
 */

export const RAW_EXTENSIONS = [
  '.CR3',
  '.CR2',
  '.CRW',
  '.ARW',
  '.SR2',
  '.NEF',
  '.NRW',
  '.RAF',
  '.DNG',
  '.ORF',
  '.RW2',
  '.PEF',
  '.SRW',
] as const;

export const VIDEO_EXTENSIONS = [
  '.MP4',
  '.MOV',
  '.MTS',
  '.M2TS',
  '.MXF',
  '.M4V',
  '.MKV',
  '.AVI',
  '.INSV',
  '.360',
  '.BRAW',
  '.CRM',
] as const;

export const AUDIO_EXTENSIONS = [
  '.WAV',
  '.MP3',
  '.M4A',
  '.AAC',
  '.FLAC',
] as const;

export const JPG_EXTENSIONS = [
  '.JPG',
  '.JPEG',
] as const;

export const HEIF_EXTENSIONS = [
  '.HIF',
  '.HEIF',
  '.HEIC',
] as const;

export const OTHER_IMAGE_EXTENSIONS = [
  '.PNG',
  '.TIF',
  '.TIFF',
  '.WEBP',
] as const;

export const IMAGE_EXTENSIONS = [
  ...JPG_EXTENSIONS,
  ...HEIF_EXTENSIONS,
  ...OTHER_IMAGE_EXTENSIONS,
] as const;

export const SUPPORTED_MEDIA_EXTENSIONS = [
  ...RAW_EXTENSIONS,
  ...VIDEO_EXTENSIONS,
  ...AUDIO_EXTENSIONS,
  ...IMAGE_EXTENSIONS,
] as const;

const RAW_SET = new Set<string>(RAW_EXTENSIONS);
const VIDEO_SET = new Set<string>(VIDEO_EXTENSIONS);
const AUDIO_SET = new Set<string>(AUDIO_EXTENSIONS);
const JPG_SET = new Set<string>(JPG_EXTENSIONS);
const HEIF_SET = new Set<string>(HEIF_EXTENSIONS);
const IMAGE_SET = new Set<string>(IMAGE_EXTENSIONS);
const ALL_MEDIA_SET = new Set<string>(SUPPORTED_MEDIA_EXTENSIONS);

function normalizeExt(ext: string): string {
  const trimmed = (ext || '').trim().toUpperCase();
  if (!trimmed) return '';
  return trimmed.startsWith('.') ? trimmed : `.${trimmed}`;
}

export function isRawExtension(ext: string): boolean {
  return RAW_SET.has(normalizeExt(ext));
}

export function isVideoExtension(ext: string): boolean {
  return VIDEO_SET.has(normalizeExt(ext));
}

export function isAudioExtension(ext: string): boolean {
  return AUDIO_SET.has(normalizeExt(ext));
}

export function isJpgExtension(ext: string): boolean {
  return JPG_SET.has(normalizeExt(ext));
}

export function isHeifExtension(ext: string): boolean {
  return HEIF_SET.has(normalizeExt(ext));
}

export function isImageExtension(ext: string): boolean {
  return IMAGE_SET.has(normalizeExt(ext));
}

export function isSupportedMediaExtension(ext: string): boolean {
  return ALL_MEDIA_SET.has(normalizeExt(ext));
}
