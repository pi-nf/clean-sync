/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_APP_TOKEN?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}

interface Window {
  __CFX_APP_TOKEN__?: string;
}
