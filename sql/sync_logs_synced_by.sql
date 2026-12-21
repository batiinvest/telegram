-- sync_logs.synced_by — 방 멤버수 동기화를 '누가' 요청했는지 (앱에서 누른 사용자)
-- 없으면 bot_requests._handle_sync 의 insert 가 PGRST204 로 통째 실패했다(2026-12-21 BotReq #13).
-- 프론트 js/pages.js 는 synced_at + synced_by 로 동기화 묶음을 만들어 보여준다(없으면 빈값 처리).
ALTER TABLE public.sync_logs
  ADD COLUMN IF NOT EXISTS synced_by text;

COMMENT ON COLUMN public.sync_logs.synced_by IS '동기화를 요청한 사용자(앱 요청만, 스케줄 동기화는 NULL)';
