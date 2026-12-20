// REST calls for the Ask AI v2 family (everything except the two streaming routes).
import apiClient from '../api/client';
import type { ConsentState, ThreadDetail, ThreadSummary } from './types';

export async function listThreads(limit = 20): Promise<ThreadSummary[]> {
  const r = await apiClient.get('/chat/threads', { params: { limit } });
  return Array.isArray(r.data?.threads) ? r.data.threads : [];
}
export async function getThread(id: string): Promise<ThreadDetail> {
  const r = await apiClient.get(`/chat/threads/${id}`, { params: { limit: 50 } });
  return r.data;
}
export async function deleteAllThreads(): Promise<void> {
  await apiClient.delete('/chat/threads');
}
export async function deleteThread(id: string): Promise<void> {
  await apiClient.delete(`/chat/threads/${id}`);
}
export async function sendFeedback(body: {
  message_id: string; rating: 'up' | 'down'; reason_code?: string; reason_text?: string;
}): Promise<void> {
  await apiClient.post('/chat/feedback', body);
}
export async function getConsent(): Promise<ConsentState> {
  const r = await apiClient.get('/chat/consent');
  return r.data;
}
export async function putConsent(body: { accept_notice_version?: string; improvement_consent?: boolean }): Promise<ConsentState> {
  const r = await apiClient.put('/chat/consent', body);
  return r.data;
}
