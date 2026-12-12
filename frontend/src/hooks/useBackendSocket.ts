import { useEffect, useRef } from 'react';
import { buildWsUrl, getAppToken, refreshAppToken } from '../api/client';
import type { BackendSocketEvent } from '../types';

const KNOWN_SOCKET_EVENT_TYPES = new Set<BackendSocketEvent['type']>([
  'volume_mounted',
  'camera_card_detected',
  'volume_unmounted',
  'active_card_updated',
  'scan_started',
  'scan_status',
  'card_scan_progress',
  'hashing_progress',
  'scan_completed',
  'scan_error',
  'local_scan_started',
  'local_scan_progress',
  'local_scan_completed',
  'cloud_index_started',
  'cloud_index_status',
  'cloud_index_progress',
  'cloud_index_completed',
  'cloud_index_error',
  'copy_started',
  'copy_progress',
  'copy_completed',
  'copy_error',
  'gdrive_upload_started',
  'gdrive_upload_progress',
  'gdrive_upload_queue_updated',
  'gdrive_upload_completed',
  'gdrive_upload_error',
  'delete_started',
  'delete_progress',
  'files_deleted_from_card',
  'delete_error',
  'file_status_updated',
]);

export function isBackendSocketEvent(value: unknown): value is BackendSocketEvent {
  if (!value || typeof value !== 'object' || !('type' in value)) {
    return false;
  }
  const typeVal = (value as { type: unknown }).type;
  return typeof typeVal === 'string' && KNOWN_SOCKET_EVENT_TYPES.has(typeVal as BackendSocketEvent['type']);
}

interface UseBackendSocketOptions {
  onMessage: (event: BackendSocketEvent) => void;
  onOpen: () => void;
}

/**
 * StrictMode-safe WebSocket connection manager.
 * - Attaches `?token=<appToken>` handshake query parameter.
 * - Tracks `disposed` flag and clears keep-alive + reconnect timers on unmount so
 *   React StrictMode double-mounts never leak duplicate sockets or orphan reconnect loops.
 * - Triggers `onOpen` on initial connect and every reconnect so live job flags recover.
 */
export function useBackendSocket({ onMessage, onOpen }: UseBackendSocketOptions): void {
  const onMessageRef = useRef(onMessage);
  const onOpenRef = useRef(onOpen);

  useEffect(() => {
    onMessageRef.current = onMessage;
  }, [onMessage]);

  useEffect(() => {
    onOpenRef.current = onOpen;
  }, [onOpen]);

  useEffect(() => {
    let disposed = false;
    let ws: WebSocket | null = null;
    let keepAliveTimer: ReturnType<typeof setInterval> | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let backoffMs = 1000;

    const clearTimers = () => {
      if (keepAliveTimer !== null) {
        clearInterval(keepAliveTimer);
        keepAliveTimer = null;
      }
      if (reconnectTimer !== null) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    };

    const connect = () => {
      if (disposed) return;

      let openedThisAttempt = false;
      const socket = new WebSocket(buildWsUrl());
      ws = socket;

      socket.onopen = () => {
        if (disposed) {
          socket.close();
          return;
        }
        openedThisAttempt = true;
        backoffMs = 1000;
        clearTimers();
        keepAliveTimer = setInterval(() => {
          if (!disposed && socket.readyState === WebSocket.OPEN) {
            socket.send('ping');
          }
        }, 20000);
        onOpenRef.current();
      };

      socket.onmessage = (event: MessageEvent<unknown>) => {
        if (disposed || typeof event.data !== 'string' || event.data === 'pong') {
          return;
        }
        try {
          const parsed: unknown = JSON.parse(event.data);
          if (isBackendSocketEvent(parsed)) {
            onMessageRef.current(parsed);
          }
        } catch {
          // Ignore non-JSON frames
        }
      };

      socket.onclose = () => {
        clearTimers();
        if (disposed) return;
        if (!openedThisAttempt) {
          const prevToken = getAppToken();
          void refreshAppToken().then((fresh) => {
            if (disposed) return;
            if (fresh && fresh !== prevToken) {
              backoffMs = 1000;
              reconnectTimer = setTimeout(connect, 300);
            } else {
              const waitMs = backoffMs;
              backoffMs = Math.min(15000, backoffMs * 2);
              reconnectTimer = setTimeout(connect, waitMs);
            }
          });
        } else {
          reconnectTimer = setTimeout(connect, 1500);
        }
      };

      socket.onerror = () => {
        // Browser dispatches `onclose` immediately following `onerror`
      };
    };

    connect();

    return () => {
      disposed = true;
      clearTimers();
      if (ws) {
        ws.onopen = null;
        ws.onmessage = null;
        ws.onclose = null;
        ws.onerror = null;
        if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
          ws.close();
        }
        ws = null;
      }
    };
  }, []);
}
