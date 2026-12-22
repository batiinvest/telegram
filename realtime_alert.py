import html
import requests 
import datetime
import time
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from managers import market_timer, HistoryManager
from format_utils import fmt_change_pct
from logger_config import mask_secrets   # 관리자 방에 직접 띄우는 오류 문구용(요청 URL의 /bot<토큰>/ 등)
# ✅ 통합 API 모듈 및 설정
import stock_api  
from config import (
    TELEGRAM_BOT_TOKEN,
    DEFAULT_CHAT_ID,
    COMMON_BUTTON,
    COMPANY_CODES,
    COMPANY_CHAT_IDS,
    INDUSTRY_CHAT_IDS,
)

try:
    from supabase_bridge import bridge as _bridge
    _BRIDGE_OK = True
except Exception:
    _BRIDGE_OK = False

# ══════════════════════════════════════════
#  시세 알림 임계값 (기본값 — DB에서 덮어씀)
# ══════════════════════════════════════════
ALERT_SURGE_THRESHOLD = 15.0   # 급등 기준 (%)
ALERT_UP_THRESHOLD    =  5.0   # 강세 기준 (%)
ALERT_DOWN_THRESHOLD  = -5.0   # 약세 기준 (%)

# 운영 채널 — 여기서 친 명령어를 받아 준다(allowed_configs). 공개 채널이라 관리자에게 가는 글은 보내지 않는다:
# 제보 승인 요청이 보낸이 이름과 함께 여기 올라갔다(12-23). 관리자 방은 telegram_utils.get_admin_chat_id().
ADMIN_CHAT_ID = "@batiinvest"

# 신뢰도 낮은 뉴스 출처 — telegram_utils.py 단일 정의에서 로드
from telegram_utils import LOW_TRUST_SOURCES


def _log_alert(chat_id, msg: str):
    """실시간 시세 알림도 notice_history에 남긴다 — 예전엔 sent_alert.txt(서버 파일)뿐이라
    무엇이 어느 방에 나갔는지 사후 점검할 수 없었다(2026-10-28). 실패해도 무시."""
    try:
        import re
        from supabase_bridge import bridge as _b
        text = re.sub(r'<[^>]+>', '', msg).replace('\n', ' ').strip()
        _b.log_notice(target=str(chat_id), content=f"[시세알림] {text}", sent_count=1, ok_count=1)
    except Exception:
        pass


def _load_alert_config():
    """app_config에서 시세 알림 임계값, 어드민 채팅방, 신뢰도 낮은 출처 로드"""
    global ALERT_SURGE_THRESHOLD, ALERT_UP_THRESHOLD, ALERT_DOWN_THRESHOLD
    global ADMIN_CHAT_ID, LOW_TRUST_SOURCES
    if not _BRIDGE_OK:
        return
    try:
        client = _bridge._get_client()
        if not client:
            return
        keys = ['alert_threshold_surge', 'alert_threshold_up', 'alert_threshold_down',
                'admin_chat_id', 'news_low_trust_sources']
        res = client.table('app_config').select('key,value').in_('key', keys).execute()
        cfg = {r['key']: r['value'] for r in (res.data or [])}

        if cfg.get('alert_threshold_surge'):
            ALERT_SURGE_THRESHOLD = float(cfg['alert_threshold_surge'])
        if cfg.get('alert_threshold_up'):
            ALERT_UP_THRESHOLD = float(cfg['alert_threshold_up'])
        if cfg.get('alert_threshold_down'):
            ALERT_DOWN_THRESHOLD = float(cfg['alert_threshold_down'])
        if cfg.get('admin_chat_id'):
            ADMIN_CHAT_ID = cfg['admin_chat_id'].strip()
        if cfg.get('news_low_trust_sources'):
            LOW_TRUST_SOURCES = [s.strip() for s in cfg['news_low_trust_sources'].split(',') if s.strip()]

        logging.info(
            f"✅ [시세봇] 설정 로드 — "
            f"급등:{ALERT_SURGE_THRESHOLD}% 강세:{ALERT_UP_THRESHOLD}% "
            f"약세:{ALERT_DOWN_THRESHOLD}% 운영 채널:{ADMIN_CHAT_ID}"
        )
    except Exception as e:
        logging.warning(f"⚠️ [시세봇] 설정 로드 실패 (기본값 사용): {e}")


class KisMyStockScanner:
    def __init__(self):
        # 파일 기반 중복 방지 — 재시작해도 당일 발송 기록 유지
        self.sent_history = HistoryManager("sent_alert.txt", max_len=1000)
        self.last_update_id = 0
        self.listener_session = requests.Session()
        self.stock_memory = {}
        self.pending_reports = {} 
        self.input_wait_list = {}
        
        # ✅ [최적화] 스레드 풀 및 락 설정
        self.executor = ThreadPoolExecutor(max_workers=5)
        self._lock = threading.Lock()

        self.chat_id_to_code = {}
        self.chat_id_to_name = {}
        self.allowed_configs = []

        # DB에서 알림 임계값·어드민 채팅방·신뢰도 출처 로드
        _load_alert_config()

        # 방 매핑 빌드 + reload 시 재빌드 등록
        # (기존엔 시작 시 1회 스냅샷이라 대시보드에서 방 추가해도 명령어 무반응 — 재시작 필요했음)
        self._rebuild_room_maps()
        try:
            from config import on_reload as _on_reload
            _on_reload(self._rebuild_room_maps, key="scanner_room_maps")
        except Exception as _ore:
            logging.warning(f"⚠️ [시세봇] reload 콜백 등록 실패: {_ore}")

        # ===============================================================
        # 🎮 [Refactor] Dictionary Dispatcher (명령어 매핑)
        # ===============================================================
        self.commands = {
            # 1. 도움말
            "/?": self.cmd_help,
            "/도움말": self.cmd_help,

            # 2. 산업방 전용
            "/업황": self.cmd_sector_status,
            "/자금": self.cmd_sector_funds,
            "/테마": self.cmd_theme_analysis,
            "/비교": self.cmd_sector_comparison,
            "/시총순": self.cmd_industry_cap_ranking,
            "/실적": self.cmd_industry_financial_ranking,

            # 3. 메인방 전용
            "/전광판": self.cmd_market_board,
            "/랭킹": self.cmd_ranking,

            # 4. 공용/특수
            "/섹터비교": self.cmd_compare_sectors,

            # 5. 종목 분석 (대상 종목 필요)
            "/주가": self.cmd_stock_price,
            "/수급": self.cmd_stock_supply,
            "/진단": self.cmd_stock_chart,
            "/차트": self.cmd_stock_chart,
            "/재무": self.cmd_stock_finance,
            "/브리핑": self.cmd_stock_briefing,
            "/일정": self.cmd_stock_briefing
        }

    def _rebuild_room_maps(self):
        """COMPANY/INDUSTRY_CHAT_IDS 공유 컨테이너 기준으로 리스너 매핑 재빌드.
        __init__ 1회 + config.reload_company_data() 콜백으로 호출 (방 추가 즉시 반영)."""
        code_map, name_map = {}, {}
        for name, chat_id in COMPANY_CHAT_IDS.items():
            if name in COMPANY_CODES:
                str_cid = str(chat_id)
                code_map[str_cid] = COMPANY_CODES[name]
                name_map[str_cid] = name
        self.chat_id_to_code = code_map
        self.chat_id_to_name = name_map
        self.allowed_configs = [
            str(x) for x in list(COMPANY_CHAT_IDS.values())
            + list(INDUSTRY_CHAT_IDS.values())
            + [DEFAULT_CHAT_ID, ADMIN_CHAT_ID]
        ]
        logging.info(f"✅ [시세봇] 방 매핑 갱신 — 종목방 {len(code_map)}개 / 허용 {len(self.allowed_configs)}개")

    # ===============================================================
    # 🕵️‍♂️ 내부 로직 (감시 루프)
    # ===============================================================
    def monitoring_loop(self):
        logging.info("🕵️‍♂️ 바티대리 감시 업무 시작 (09:00 ~ 15:30)")
        while True:
            try:
                # 1. 장 운영 시간 (08:50 ~ 15:30) - market_timer로 한 번에 체크
                if market_timer.is_market_open():
                    self.check_my_stocks()
                    time.sleep(30) # 장중에는 30초 주기

                # 2. 장 마감 후 및 주말
                else:
                    # 메모리 청소 (stock_memory만 — sent_history는 파일 기반이라 재시작 안전)
                    if self.stock_memory:
                        with self._lock:
                            self.stock_memory.clear()
                            logging.info("🌙 업무 마감/자정: 메모리 초기화 완료")

                    # (2) 야간/주말 절전 모드 최적화
                    # 현재 시간 가져오기 (KST 기준)
                    now_hour = market_timer.get_now().hour

                    # 주말이거나, 16시 이후 또는 07시 이전이면 '푹' 잠 (1시간)
                    if not market_timer.is_weekday() or (now_hour >= 16 or now_hour < 7):
                        time.sleep(3600)
                    else:
                        # 07시~08:50 사이 평일 아침에는 대기 (1분)
                        time.sleep(60)

            except Exception as e:
                logging.error(f"Monitor Loop Error: {e}")
                time.sleep(60)

    def check_my_stocks(self):
        targets = [name for name in COMPANY_CHAT_IDS.keys() if name in COMPANY_CODES]
        future_to_name = {
            self.executor.submit(self._check_single_stock, name): name 
            for name in targets
        }
        for future in as_completed(future_to_name):
            try: future.result()
            except Exception: pass

    def _check_single_stock(self, name):
        raw_code = COMPANY_CODES[name]
        chat_id = COMPANY_CHAT_IDS[name]
        
        # max_age=0: 감시봇은 항상 신선값 (캐시를 채우는 공급자 — 뉴스/공시봇이 재사용)
        data = stock_api.get_raw_price(raw_code, max_age=0)
        if not data: return
        
        try:
            price = int(data['stck_prpr'])
            rate = float(data['prdy_ctrt'])
            status_code = data.get('iscd_stat_cls_code', '00').strip()
            upper = int(data['stck_mxpr'])
            lower = int(data['stck_llam'])

            if status_code in ['58', '59']:
                 self._send_once(f"{raw_code}_VI", chat_id, f"🧊 <b>[{name} VI 발동]</b>\n변동성 완화 장치 발동!\n💰 현재가: {price:,}원 ({fmt_change_pct(rate)})")
            elif price >= upper:
                self._send_once(f"{raw_code}_UPPER", chat_id, f"🛑 <b>[{name} 상한가]</b>\n문 닫았습니다! ({fmt_change_pct(rate)})\n💰 현재가: {price:,}원")
            elif price <= lower:
                self._send_once(f"{raw_code}_LOWER", chat_id, f"😱 <b>[{name} 하한가]</b>\n대응 확인! ({fmt_change_pct(rate)})\n💰 현재가: {price:,}원")
            elif rate >= ALERT_SURGE_THRESHOLD:
                self._send_once(f"{raw_code}_UP_15", chat_id, f"🚀 <b>[{name} 급등]</b>\n수급 유입 ({fmt_change_pct(rate)})\n💰 현재가: {price:,}원")
            elif rate >= ALERT_UP_THRESHOLD:
                self._send_once(f"{raw_code}_UP_5", chat_id, f"📈 <b>[{name} 강세]</b>\n{ALERT_UP_THRESHOLD}% 이상 상승 중 ({fmt_change_pct(rate)})\n💰 현재가: {price:,}원")
            elif rate <= ALERT_DOWN_THRESHOLD:
                self._send_once(f"{raw_code}_DOWN_5", chat_id, f"📉 <b>[{name} 약세]</b>\n{abs(ALERT_DOWN_THRESHOLD)}% 이상 하락 중 ({fmt_change_pct(rate)})\n💰 현재가: {price:,}원")
                
        except Exception as e:
            logging.error(f"Logic Error in {name}: {e}")

    def _send_once(self, key, chat_id, msg):
        # sent_alert.txt는 일자별 초기화가 없어 전일 키가 오늘 알림을 막음 → 날짜 접두 필수
        key = f"{market_timer.get_now().strftime('%Y%m%d')}_{key}"
        ok = False
        with self._lock:
            if not self.sent_history.contains(key):
                # 발송 성공한 경우에만 기록 — 실패(429/네트워크 등) 시 미기록으로 다음 사이클 재시도.
                # (급변동장 429는 급등·상한가 알림과 동시다발 → 무조건 기록하면 그 순간 알림 영구 소실)
                ok = stock_api.send_telegram(chat_id, msg)
                if ok:
                    self.sent_history.add(key)
        if ok:   # DB 기록은 잠금 밖에서 — 알림 루프를 늦추지 않게
            _log_alert(chat_id, msg)

    # ===============================================================
    # 🛠️ [Helper] 제보 및 관리자 기능 (기존 로직 복원)
    # ===============================================================
    def delete_message(self, chat_id, message_id):
        try:
            url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/deleteMessage"
            self.listener_session.post(url, json={"chat_id": chat_id, "message_id": message_id})
        except: pass 

    def send_report_approval(self, report_id, reporter, content) -> bool:
        """제보 승인 요청을 관리자 방으로. 못 보냈으면 False — 공개방으로 대신 보내지 않는다."""
        from telegram_utils import get_admin_chat_id
        admin = get_admin_chat_id()
        if not admin:
            return False
        keyboard = {
            "inline_keyboard": [
                [
                    {"text": "📅 일정 등록 (날짜)", "callback_data": f"REP|SCH|{report_id}"},
                    {"text": "💡 투자포인트(재료) 등록", "callback_data": f"REP|PNT|{report_id}"}
                ],
                [
                    {"text": "❌ 거절 (삭제)", "callback_data": f"REP|DEL|{report_id}"}
                ]
            ]
        }
        msg = (
            f"📩 <b>[새로운 제보 도착]</b>\n"
            f"👤 보낸이: {html.escape(reporter, quote=False)}\n"
            f"📝 내용: {html.escape(content, quote=False)}\n\n"
            f"어디에 등록하시겠습니까?"
        )
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        try:
            res = self.listener_session.post(url, json={"chat_id": admin, "text": msg, "parse_mode": "HTML",
                                                        "reply_markup": keyboard}, timeout=10)
        except requests.RequestException as e:
            logging.error(f"❌ [제보] 관리자 방 발송 오류: {mask_secrets(e)}")
            return False
        if res.status_code != 200:
            logging.error(f"❌ [제보] 관리자 방 발송 실패: {res.status_code} {mask_secrets(res.text)[:200]}")
        return res.status_code == 200

    def process_report(self, chat_id, message_id, user_name, text):
        self.delete_message(chat_id, message_id)
        content = text.replace("/제보", "").strip()
        if not content: return

        report_id = str(uuid.uuid4())[:8]
        self.pending_reports[report_id] = {
            "reporter": user_name,
            "content": content,
            "origin_chat": chat_id
        }
        if not self.send_report_approval(report_id, user_name, content):
            # 올린 글은 이미 지웠으니, 전달하지 못했으면 쓴 사람이 알아야 다시 올린다
            self.pending_reports.pop(report_id, None)
            stock_api.send_telegram(chat_id, "⚠️ 제보를 전달하지 못했습니다. 잠시 뒤 다시 올려 주세요.")

    def process_admin_input(self, chat_id, text):
        if chat_id not in self.input_wait_list: return
        
        task = self.input_wait_list.pop(chat_id)
        target_tab = task['tab']
        origin_msg_id = task['origin_msg_id']
        
        if ',' in text: tokens = [t.strip() for t in text.split(',')]
        else: tokens = text.split(maxsplit=2)
        
        stock_name = ""; date_str = ""; note = ""; success = False
        # 기본 날짜: 오늘
        today_str = datetime.datetime.now().strftime("%Y-%m-%d")

        if target_tab == "일정":
            if len(tokens) >= 3:
                stock_name = tokens[0]; date_str = tokens[1]; note = ", ".join(tokens[2:]) 
            elif len(tokens) == 2:
                stock_name = tokens[0]; date_str = today_str; note = tokens[1]
            else:
                stock_api.send_telegram(chat_id, "⚠️ 형식이 맞지 않습니다.")
                return
            success = stock_api.add_to_google_sheet("일정", [stock_name, date_str, note])

        else:
            # 투자포인트 로직
            if len(tokens) >= 2:
                stock_name = tokens[0]
                note = ", ".join(tokens[1:]) 
                date_str = today_str
            else:
                stock_api.send_telegram(chat_id, "⚠️ 형식이 맞지 않습니다.")
                return
            success = stock_api.update_investment_point(stock_name, note, date_str)
            
        result_msg = ""
        if success:
            result_msg = f"✅ <b>[{target_tab}]</b> 등록 완료!\n📝 <b>입력값:</b> {html.escape(text, quote=False)}"
        else:
            result_msg = f"❌ 등록 실패 (API 오류)\n입력값: {html.escape(text, quote=False)}"

        edit_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/editMessageText"
        self.listener_session.post(edit_url, json={
            "chat_id": chat_id,
            "message_id": origin_msg_id,
            "text": result_msg,
            "parse_mode": "HTML"
        })

    # ===============================================================
    # 🛠️ [Helper] 컨텍스트 및 종목 파싱
    # ===============================================================
    def _get_chat_context(self, chat_id, matched_key):
        """채팅방의 종류(메인, 산업, 일반)와 현재 산업명을 반환"""
        is_main_room = (matched_key == DEFAULT_CHAT_ID) or (str(chat_id) == str(DEFAULT_CHAT_ID))
        current_industry = None
        
        if not is_main_room:
            # 1. ID로 찾기
            for ind_name, ind_id in INDUSTRY_CHAT_IDS.items():
                if str(ind_id) == str(chat_id):
                    current_industry = ind_name
                    break
            # 2. 유저네임(@...)으로 찾기
            if not current_industry and matched_key:
                for ind_name, ind_id in INDUSTRY_CHAT_IDS.items():
                    if str(ind_id).lower() == str(matched_key).lower():
                        current_industry = ind_name
                        break
        
        return {
            "is_main": is_main_room,
            "is_industry": (current_industry is not None),
            "industry_name": current_industry,
            "matched_key": matched_key
        }

    def _resolve_target_stock(self, args, matched_key):
        target_code = None
        target_name = ""

        # 1. 인자 O
        if len(args) >= 1:
            input_name = args[0]
            if input_name in COMPANY_CODES:
                target_code = COMPANY_CODES[input_name]
                target_name = input_name
                return target_code, target_name
            else:
                return None, input_name 

        # 2. 인자 X, 종목방 O
        if matched_key and matched_key in self.chat_id_to_code:
            target_code = self.chat_id_to_code[matched_key]
            target_name = self.chat_id_to_name[matched_key]
            return target_code, target_name

        return None, None

    # ===============================================================
    # 🛠️ [Refactor] 공통 실행 헬퍼 (반복 코드 제거기)
    # ===============================================================
    def _exec_industry_cmd(self, chat_id, ctx, wait_msg, api_func, *args):
        """산업방 명령어 실행을 위한 공통 래퍼"""
        if not ctx["is_industry"]:
            stock_api.send_telegram(chat_id, "⚠️ <b>산업별 채팅방</b> 전용 명령어입니다.")
            return
        
        # 대기 메시지가 있는 경우만 전송
        if wait_msg:
            stock_api.send_telegram(chat_id, wait_msg)
            
        # API 호출 및 결과 전송
        msg = api_func(ctx["industry_name"], *args)
        stock_api.send_telegram(chat_id, msg,keyboard=COMMON_BUTTON)

    def _exec_main_cmd(self, chat_id, ctx, wait_msg, api_func):
        """메인방 명령어 실행을 위한 공통 래퍼"""
        if not ctx["is_main"]:
            stock_api.send_telegram(chat_id, f"⚠️ 메인 채팅방({DEFAULT_CHAT_ID}) 전용입니다.")
            return
        stock_api.send_telegram(chat_id, wait_msg)
        msg = api_func()
        stock_api.send_telegram(chat_id, msg,keyboard=COMMON_BUTTON)

    # ===============================================================
    # 🎮 [Handlers] 리팩토링된 명령어 핸들러
    # ===============================================================
    def cmd_help(self, chat_id, args, ctx):
        if ctx["is_main"]:
            msg = (
                "🔭 <b>[바티인베스트 메인 본부]</b>\n════════════\n"
                "<b>1. /전광판</b> : 시장 지수 및 섹터 랭킹\n"
                "<b>2. /랭킹</b> : 급등/급락 종목 Top 5\n"
                "<b>3. /섹터비교 A B</b> : 수익률 대결\n════════════"
            )
        elif ctx["is_industry"]:
            msg = (
                f"🏭 <b>[{ctx['industry_name']} 산업방 매뉴얼]</b>\n════════════\n"
                "<b>1. /업황</b> : 섹터 등락 및 주도주\n"
                "<b>2. /자금</b> : 수급 흐름\n"
                "<b>3. /테마</b> : 전체 테마 리스트\n"
                "<b>4. /테마 [이름]</b> : 상세 분석\n"
                "<b>5. /시총순</b> : 전체 종목 시총순 랭킹\n"
                "<b>6. /실적</b> : 전체 종목 실적 랭킹\n════════════"
            )
        else:
            msg = (
                "💼 <b>[채팅방 매뉴얼]</b>\n════════════\n"
                "<b>1. /주가</b> : 시세 팩트 체크\n"
                "<b>2. /브리핑</b> : 투자포인트 & 일정\n"
                "<b>3. /재무</b> : 매출/영업이익 추이\n"
                "<b>4. /수급</b> : 외인/기관 매매 동향\n"
                "<b>5. /진단</b> : 차트 기술적 분석\n"
                "<b>6. /제보 [내용]</b>\n"
                "   (일정: /제보 삼성전자 3/20 주주총회)\n"
                "   (투자포인트: /제보 현대차 역대 최고 실적 달성)\n════════════"
            )
        stock_api.send_telegram(chat_id, msg)

    # --- 1. 산업방 전용 (리팩토링) ---
    def cmd_sector_status(self, chat_id, args, ctx):
        self._exec_industry_cmd(chat_id, ctx, f"🔍 <b>[{ctx['industry_name']}]</b> 시황 분석 중...", stock_api.get_sector_status)

    def cmd_sector_funds(self, chat_id, args, ctx):
        self._exec_industry_cmd(chat_id, ctx, f"💰 <b>[{ctx['industry_name']}]</b> 자금 흐름 집계 중...", stock_api.get_sector_funds)

    def cmd_industry_cap_ranking(self, chat_id, args, ctx):
        self._exec_industry_cmd(chat_id, ctx, f"📊 <b>[{ctx['industry_name']}]</b> 줄 세우는 중...", stock_api.get_industry_cap_ranking)

    def cmd_industry_financial_ranking(self, chat_id, args, ctx):
        self._exec_industry_cmd(chat_id, ctx, f"📊 <b>[{ctx['industry_name']}]</b> 재무 분석 중...", stock_api.get_industry_financial_ranking)

    def cmd_theme_analysis(self, chat_id, args, ctx):
        if not ctx["is_industry"]:
            stock_api.send_telegram(chat_id, "⚠️ <b>산업별 채팅방</b> 전용 명령어입니다.")
            return
        
        if not args:
            stock_api.send_telegram(chat_id, f"🔍 <b>[{ctx['industry_name']}]</b> 전체 테마 분석 중...")
            msg = stock_api.get_industry_theme_ranking(ctx["industry_name"])
        else:
            msg = stock_api.get_theme_analysis(args[0])
        stock_api.send_telegram(chat_id, msg,keyboard=COMMON_BUTTON)

    def cmd_sector_comparison(self, chat_id, args, ctx):
        if not ctx["is_industry"]:
            stock_api.send_telegram(chat_id, "⚠️ <b>산업별 채팅방</b> 전용 명령어입니다.")
            return

        target_name = args[0] if args else ctx["industry_name"]
        msg_txt = f"🧩 <b>'{target_name}'</b> 분석 중..." if args else f"📊 <b>[{target_name}]</b> 전체 분석 중..."
        
        stock_api.send_telegram(chat_id, f"{msg_txt}\n(잠시만 기다려주세요)")
        msg = stock_api.get_sector_fundamental_comparison(target_name)
        stock_api.send_telegram(chat_id, msg,keyboard=COMMON_BUTTON)

    # --- 2. 메인방 전용 (리팩토링) ---
    def cmd_market_board(self, chat_id, args, ctx):
        self._exec_main_cmd(chat_id, ctx, "🔭 <b>시장 데이터 집계 중...</b>", stock_api.get_market_scoreboard)

    def cmd_ranking(self, chat_id, args, ctx):
        self._exec_main_cmd(chat_id, ctx, "🏆 <b>랭킹 산출 중...</b>", stock_api.get_universe_ranking)

    # --- 3. 공용 명령어 ---
    def cmd_compare_sectors(self, chat_id, args, ctx):
        if len(args) < 2:
            stock_api.send_telegram(chat_id, "⚠️ 사용법: /섹터비교 [섹터1] [섹터2]")
            return
        msg = stock_api.compare_sectors(args[0], args[1])
        stock_api.send_telegram(chat_id, msg,keyboard=COMMON_BUTTON)

    # --- 4. 종목 분석 (공통 실행기 사용) ---
    def _execute_stock_command(self, chat_id, args, ctx, api_func, fail_msg):
        code, name = self._resolve_target_stock(args, ctx["matched_key"])
        if not code:
            if name: stock_api.send_telegram(chat_id, f"❓ <b>'{name}'</b> 종목을 찾을 수 없습니다.")
            else: stock_api.send_telegram(chat_id, "⚠️ 종목명을 입력해주세요. (예: /주가 삼성전자)")
            return

        try:
            if api_func.__code__.co_argcount == 2:
                msg = api_func(code, name)
            else:
                msg = api_func(name)
        except:
            msg = api_func(name)
        
        if msg: stock_api.send_telegram(chat_id, msg,keyboard=COMMON_BUTTON)
        else: stock_api.send_telegram(chat_id, f"❌ <b>[{name}]</b> {fail_msg}")

    def cmd_stock_price(self, chat_id, args, ctx):
        self._execute_stock_command(chat_id, args, ctx, stock_api.get_stock_detail, "데이터 조회 실패")

    def cmd_stock_supply(self, chat_id, args, ctx):
        self._execute_stock_command(chat_id, args, ctx, stock_api.get_investor_trend_cumulative, "수급 데이터 없음")

    def cmd_stock_chart(self, chat_id, args, ctx):
        self._execute_stock_command(chat_id, args, ctx, stock_api.get_stock_chart, "차트 분석 실패")

    def cmd_stock_finance(self, chat_id, args, ctx):
        self._execute_stock_command(chat_id, args, ctx, stock_api.get_stock_fundamental, "재무 정보 없음")
    
    def cmd_stock_briefing(self, chat_id, args, ctx):
        self._execute_stock_command(chat_id, args, ctx, stock_api.get_stock_briefing, "브리핑 정보 없음")

    # ===============================================================
    # 🚀 [Main Dispatcher] 명령어 처리 진입점
    # ===============================================================
    def handle_command(self, chat_id, text, matched_key=None):
        parts = text.split()
        if not parts: return
        
        cmd = parts[0]
        args = parts[1:]

        handler = self.commands.get(cmd)
        if not handler: return

        ctx = self._get_chat_context(chat_id, matched_key)

        try:
            handler(chat_id, args, ctx)
        except Exception as e:
            logging.error(f"Command Execution Error ({cmd}): {e}")
            stock_api.send_telegram(chat_id, f"❌ 명령 처리 중 오류 발생: {e}")

    def _handle_my_chat_member(self, mcm: dict):
        """봇 자신이 그룹 관리자로 추가되면 chat_id 자동 등록 (room_access 위임)."""
        try:
            chat = mcm.get("chat", {})
            if chat.get("type") not in ("group", "supergroup"):
                return
            status = mcm.get("new_chat_member", {}).get("status", "")
            if status in ("administrator", "member", "creator"):
                import room_access as _ra
                _ra.handle_bot_added_to_group(chat.get("id"), chat.get("title"))
        except Exception as e:
            logging.error(f"[my_chat_member] 오류: {e}")

    def _handle_chat_member(self, cm: dict):
        """프로 채널 멤버 입장/퇴장 감지 → in_channel DB 자동 동기화."""
        # 유료방 실제 입장 완료 감지 → approved→joined + 관리자 알림
        try:
            _chat = cm.get('chat', {})
            _cid = _chat.get('id')
            _new = cm.get('new_chat_member', {})
            _uid = _new.get('user', {}).get('id')
            _st = _new.get('status', '')
            if _cid and _uid and _st in ('member', 'administrator', 'creator'):
                import room_access as _ra
                _r = _ra.mark_joined(_uid, _cid)
                if _r:
                    _nm, _rn = _r
                    _admin = _ra._get_admin_chat()
                    if _admin:
                        _ra._tg('sendMessage', chat_id=_admin, parse_mode='HTML',
                                text='✅ <b>[입장 완료]</b> ' + _ra._esc(_nm or str(_uid)) + ' → <b>' + _ra._esc(_rn) + '</b>')
        except Exception as _je:
            logging.debug('[입장감지] ' + str(_je))
        try:
            import pro_channel as _pro

            # 이벤트가 발생한 채널 확인
            chat      = cm.get("chat", {})
            chat_id   = str(chat.get("id", ""))
            chat_user = chat.get("username", "")
            pro_cid   = _pro._pro_channel_id()   # "@batipro" 또는 숫자ID 문자열

            # 프로 채널인지 검사 (username 또는 숫자ID 비교)
            if pro_cid.startswith("@"):
                if f"@{chat_user}" != pro_cid:
                    return
            else:
                if chat_id != str(pro_cid):
                    return

            user       = cm.get("new_chat_member", {}).get("user", {})
            uid        = user.get("id")
            new_status = cm.get("new_chat_member", {}).get("status", "")

            if not uid:
                return

            # member / administrator / creator = 채널 내
            # left / kicked / restricted       = 채널 외
            in_channel = new_status in ("member", "administrator", "creator")
            _pro.sync_channel_status(uid, in_channel)
            logging.info(f"[채널멤버] {uid} in_channel={in_channel} (status={new_status})")

        except Exception as e:
            logging.error(f"[채널멤버] 처리 오류: {e}")

    def _handle_pro_callback(self, cb_id: str, chat_id: int, message_id: int, parts: list):
        """PRO 채널 승인/거절 인라인 버튼 처리."""
        base_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"

        def answer(text='', alert=False):
            try:
                self.listener_session.post(
                    f"{base_url}/answerCallbackQuery",
                    json={'callback_query_id': cb_id, 'text': text, 'show_alert': alert},
                    timeout=5
                )
            except Exception:
                pass

        def edit(text):
            try:
                self.listener_session.post(
                    f"{base_url}/editMessageText",
                    json={'chat_id': chat_id, 'message_id': message_id,
                          'text': text, 'parse_mode': 'HTML'},
                    timeout=5
                )
            except Exception:
                pass

        if len(parts) < 3:
            answer("잘못된 요청", alert=True)
            return

        action = parts[1]   # approve / reject
        try:
            uid = int(parts[2])
        except (ValueError, IndexError):
            answer("잘못된 ID", alert=True)
            return

        if action == 'approve':
            months = int(parts[3]) if len(parts) > 3 else 1
            try:
                import pro_channel as _pro
                row = _pro.add_member(uid, months=months)
                paid_until = row.get('paid_until', '?')
                ok_invite  = _pro.send_invite(uid, months=months)
                invite_str = "✅ 초대 링크 발송 완료" if ok_invite else "⚠️ 초대 링크 발송 실패"
                answer(f"✅ {months}개월 승인 완료")
                edit(
                    f"✅ <b>[승인 완료]</b>\n\n"
                    f"텔레그램 ID: <code>{uid}</code>\n"
                    f"구독 기간: <b>{months}개월</b>\n"
                    f"만료일: <b>{paid_until}</b>\n"
                    f"{invite_str}"
                )
            except Exception as e:
                logging.error(f"[PRO approve] 오류: {e}")
                answer("❌ 오류 발생", alert=True)
                edit(f"❌ <b>[승인 오류]</b>\n<code>{mask_secrets(e)}</code>")

        elif action == 'reject':
            try:
                answer("❌ 거절 처리")
                edit(
                    f"❌ <b>[거절]</b>\n\n"
                    f"텔레그램 ID: <code>{uid}</code>\n"
                    f"구독 신청이 거절되었습니다."
                )
                # 신청자에게 거절 안내 DM
                try:
                    import bot_commands as _bc
                    _bc._reply(uid,
                        "안타깝게도 이번에는 구독 신청이 승인되지 않았습니다.\n"
                        "문의사항이 있으시면 @batiinvest로 연락해 주세요."
                    )
                except Exception:
                    pass
            except Exception as e:
                logging.error(f"[PRO reject] 오류: {e}")
                answer("오류 발생")

        else:
            answer("알 수 없는 액션", alert=True)

    def _handle_room_select(self, cb_id, chat_id, message_id, callback_q, parts):
        """유료방 입장 — 구매자가 방 선택 버튼 클릭 (ROOMSEL|room_id)."""
        base_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"

        def answer(text='', alert=False):
            try:
                self.listener_session.post(
                    f"{base_url}/answerCallbackQuery",
                    json={'callback_query_id': cb_id, 'text': text, 'show_alert': alert},
                    timeout=5)
            except Exception:
                pass

        def edit(text):
            try:
                self.listener_session.post(
                    f"{base_url}/editMessageText",
                    json={'chat_id': chat_id, 'message_id': message_id,
                          'text': text, 'parse_mode': 'HTML'},
                    timeout=5)
            except Exception:
                pass

        if len(parts) < 2:
            answer("잘못된 요청", alert=True)
            return
        try:
            room_id = int(parts[1])
        except (ValueError, IndexError):
            answer("잘못된 방", alert=True)
            return

        frm      = callback_q.get('from', {})
        uid      = frm.get('id')
        username = frm.get('username', '')
        name     = f"{frm.get('first_name', '')} {frm.get('last_name', '')}".strip()

        try:
            import room_access as _ra
            ok = _ra.request_room(uid, username, name, room_id)
            if ok:
                answer("신청 접수됨 ✅")
                edit("✅ 입장 신청이 접수되었습니다.\n승인되면 입장 링크를 보내드립니다.")
            else:
                answer("처리됨")
        except Exception as e:
            logging.error(f"[ROOMSEL] 오류: {e}")
            answer("오류 발생", alert=True)

    def _handle_room_callback(self, cb_id, chat_id, message_id, parts):
        """유료방 입장 — 어드민 승인/거절 (ROOM|approve|uid|room_id)."""
        base_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"

        def answer(text='', alert=False):
            try:
                self.listener_session.post(
                    f"{base_url}/answerCallbackQuery",
                    json={'callback_query_id': cb_id, 'text': text, 'show_alert': alert},
                    timeout=5)
            except Exception:
                pass

        def edit(text):
            try:
                self.listener_session.post(
                    f"{base_url}/editMessageText",
                    json={'chat_id': chat_id, 'message_id': message_id,
                          'text': text, 'parse_mode': 'HTML'},
                    timeout=5)
            except Exception:
                pass

        if len(parts) < 4:
            answer("잘못된 요청", alert=True)
            return
        action = parts[1]
        try:
            uid     = int(parts[2])
            room_id = int(parts[3])
        except (ValueError, IndexError):
            answer("잘못된 ID", alert=True)
            return

        try:
            import room_access as _ra
            if action == 'approve':
                ok, msg = _ra.approve_room(uid, room_id, admin_id=chat_id)
                if ok:
                    answer("✅ 승인 완료")
                    edit(f"✅ <b>[입장 승인]</b>\n{msg}\nID: <code>{uid}</code>")
                else:
                    answer(f"❌ {msg}", alert=True)
                    edit(f"⚠️ <b>[승인 실패]</b>\n{msg}\nID: <code>{uid}</code>")
            elif action == 'reject':
                _ra.reject_room(uid, room_id)
                answer("거절 처리")
                edit(f"❌ <b>[입장 거절]</b>\nID: <code>{uid}</code>")
            elif action == 'reissue':
                ok, msg = _ra.reissue_room(uid, room_id, admin_id=chat_id)
                if ok:
                    answer("🔗 재발급 완료")
                    edit("🔗 <b>[링크 재발급]</b>" + chr(10) + msg + chr(10) + "ID: <code>" + str(uid) + "</code>")
                else:
                    answer("❌ " + msg, alert=True)
                    edit("⚠️ <b>[재발급 실패]</b>" + chr(10) + msg + chr(10) + "ID: <code>" + str(uid) + "</code>")
            elif action == 'ignore':
                answer("무시 처리")
                edit("➖ <b>[재발급 무시]</b>" + chr(10) + "ID: <code>" + str(uid) + "</code>")
            else:
                answer("알 수 없는 액션", alert=True)
        except Exception as e:
            logging.error(f"[ROOM callback] 오류: {e}")
            answer("❌ 오류 발생", alert=True)
            edit(f"❌ <b>[입장 처리 오류]</b>\n<code>{mask_secrets(e)}</code>")

    def _handle_group_ban(self, message, cmd):
        """그룹에서 관리자가 메시지에 답장하며 /차단 → 그 작성자 전체 방 차단(프라이버시 무관)."""
        base_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
        chat_id = message.get("chat", {}).get("id")
        mid = message.get("message_id")
        def _r(t):
            try:
                self.listener_session.post(f"{base_url}/sendMessage",
                    json={"chat_id": chat_id, "reply_to_message_id": mid,
                          "text": t, "parse_mode": "HTML"}, timeout=5)
            except Exception:
                pass
        import room_access as _ra
        clicker = (message.get("from") or {}).get("id")
        if not _ra.is_room_admin(clicker):
            return
        reply = message.get("reply_to_message")
        if not reply or not (reply.get("from") or {}).get("id"):
            _r("⚠️ 차단할 사람의 메시지에 <b>답장</b>하면서 /차단 을 보내세요.")
            return
        frm = reply["from"]
        target = frm.get("id")
        if frm.get("is_bot") or _ra.is_room_admin(target):
            _r("⚠️ 봇/관리자는 차단할 수 없습니다.")
            return
        tname = frm.get("first_name", "") or str(target)
        import spam_guard as _sg, html as _h
        unban = cmd in ("/차단해제", "/unban")
        if not unban:
            _sg._delete(chat_id, reply.get("message_id"))   # 답장한 스팸 메시지는 바로 삭제
        # 79개 방 순회는 수 초~십수 초 — 리스너를 막지 않게 별도 스레드, 결과는 spam_guard 세션으로 회신
        def _work():
            if unban:
                n = _sg.unban_all(target, reason="그룹 답장 /차단해제", name=tname)
                t = f"♻️ <b>{_h.escape(tname)}</b> (id <code>{target}</code>) — {n}개 방 차단 해제"
            else:
                n = _sg.ban_all(target, reason="그룹 답장 /차단", names={target: tname})
                t = f"🚫 <b>{_h.escape(tname)}</b> (id <code>{target}</code>) — {n}개 방에서 차단·메시지 삭제"
            _sg._tg("sendMessage", chat_id=chat_id, reply_to_message_id=mid, text=t, parse_mode="HTML")
        threading.Thread(target=_work, daemon=True).start()

    def _handle_spam_callback(self, cb_id, chat_id, message_id, callback_q, parts):
        base_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
        def answer(text='', alert=False):
            try:
                self.listener_session.post(f"{base_url}/answerCallbackQuery",
                    json={'callback_query_id': cb_id, 'text': text, 'show_alert': alert}, timeout=5)
            except Exception:
                pass
        def edit_append(suffix):
            base = (callback_q.get('message') or {}).get('text', '')
            try:
                self.listener_session.post(f"{base_url}/editMessageText",
                    json={'chat_id': chat_id, 'message_id': message_id, 'text': base + suffix}, timeout=5)
            except Exception:
                pass
        try:
            import room_access as _ra
            clicker = (callback_q.get('from') or {}).get('id')
            if not _ra.is_room_admin(clicker):
                answer('관리자 전용입니다.', alert=True)
                return
        except Exception:
            answer('권한 확인 실패', alert=True)
            return
        import spam_guard as _sg
        action = parts[1] if len(parts) > 1 else ''
        if action == 'del':
            try:
                self.listener_session.post(f"{base_url}/deleteMessage",
                    json={'chat_id': int(parts[2]), 'message_id': int(parts[3])}, timeout=5)
                answer('🗑 삭제됨')
                edit_append(chr(10) + chr(10) + '🗑 메시지 삭제됨')
            except Exception:
                answer('삭제 실패', alert=True)
            return
        if action == 'ok':
            answer('정상 처리 — 차단 안 함')
            edit_append(chr(10) + chr(10) + '✅ 정상 처리(차단 안 함)')
            return
        if action == 'ban':
            uid = parts[2]
            cid = parts[3]
            ok = _sg.ban_in(cid, uid, reason='스팸 알림 버튼(이 방)')
            answer('🚫 차단됨' if ok else '차단 실패', alert=not ok)
            edit_append((chr(10) + chr(10) + '🚫 이 방에서 차단됨') if ok else (chr(10) + chr(10) + '⚠️ 차단 실패'))
            return
        # 79개 방 순회(차단·해제)는 리스너를 막지 않게 별도 스레드 — 버튼엔 바로 '진행 중' 응답
        def _bg_edit(suffix):
            base = (callback_q.get('message') or {}).get('text', '')
            _sg._tg('editMessageText', chat_id=chat_id, message_id=message_id, text=base + suffix)
        if action in ('fban', 'fdel'):
            answer('처리 중… 끝나면 알림이 바뀝니다')
            threading.Thread(target=_sg.flood_action, args=(parts[2], action[1:], message_id),
                             daemon=True).start()
            return
        if action == 'fok':
            answer(_sg.flood_action(parts[2], 'ok', message_id))
            return
        if action == 'banall':
            uid = parts[2]
            answer('🚫 전체 방 차단 진행 중…')
            def _ban():
                n = _sg.ban_all(uid, reason='스팸 알림 버튼')
                _bg_edit(chr(10) + chr(10) + '🚫 전체 차단 완료(' + str(n) + '개 방)')
            threading.Thread(target=_ban, daemon=True).start()
            return
        if action == 'unban':
            uid = parts[2]
            answer('♻️ 차단 해제 진행 중…')
            def _unban():
                n = _sg.unban_all(uid, reason='알림 버튼 차단 해제')
                _bg_edit(chr(10) + chr(10) + '♻️ 차단 해제 완료(' + str(n) + '개 방)')
            threading.Thread(target=_unban, daemon=True).start()
            return

    def _handle_rm_callback(self, cb_id, chat_id, message_id, callback_q, parts):
        base_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
        def answer(text='', alert=False):
            try:
                self.listener_session.post(f"{base_url}/answerCallbackQuery",
                    json={'callback_query_id': cb_id, 'text': text, 'show_alert': alert}, timeout=5)
            except Exception:
                pass
        def edit(text, markup=None):
            payload = {'chat_id': chat_id, 'message_id': message_id, 'text': text, 'parse_mode': 'HTML'}
            if markup is not None:
                payload['reply_markup'] = markup
            try:
                self.listener_session.post(f"{base_url}/editMessageText", json=payload, timeout=5)
            except Exception:
                pass
        try:
            import room_access as _ra
            clicker = (callback_q.get('from') or {}).get('id')
            if not _ra.is_room_admin(clicker):
                answer('관리자 전용입니다.', alert=True)
                return
        except Exception:
            answer('권한 확인 실패', alert=True)
            return
        import bot_commands as _bc
        action = parts[1] if len(parts) > 1 else ''
        if action == 'nop':
            answer()
            return
        if action == 'pg':
            answer()
            page = int(parts[2]) if len(parts) > 2 else 0
            t, kb = _bc._build_room_list(page)
            edit(t, kb)
            return
        if action == 'room':
            answer()
            rid = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 0
            t, kb = _bc._build_room_detail(rid, page)
            edit(t, kb)
            return
        if action == 'st':
            rid = int(parts[2])
            status = parts[3]
            page = int(parts[4]) if len(parts) > 4 else 0
            ok = _ra.set_room_status(rid, status)
            answer('✅ 변경됨' if ok else '실패', alert=not ok)
            t, kb = _bc._build_room_detail(rid, page)
            edit(t, kb)
            return

    def _handle_ik_callback(self, cb_id, chat_id, message_id, callback_q, parts):
        base_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
        def answer(text='', alert=False):
            try:
                self.listener_session.post(f"{base_url}/answerCallbackQuery",
                    json={'callback_query_id': cb_id, 'text': text, 'show_alert': alert}, timeout=5)
            except Exception:
                pass
        def edit(text, markup=None):
            payload = {'chat_id': chat_id, 'message_id': message_id, 'text': text, 'parse_mode': 'HTML'}
            if markup is not None:
                payload['reply_markup'] = markup
            try:
                self.listener_session.post(f"{base_url}/editMessageText", json=payload, timeout=5)
            except Exception:
                pass
        def send(text, markup=None):
            payload = {'chat_id': chat_id, 'text': text, 'parse_mode': 'HTML'}
            if markup is not None:
                payload['reply_markup'] = markup
            try:
                self.listener_session.post(f"{base_url}/sendMessage", json=payload, timeout=5)
            except Exception:
                pass
        try:
            import room_access as _ra
            clicker = (callback_q.get('from') or {}).get('id')
            if not _ra.is_room_admin(clicker):
                answer('관리자 전용입니다.', alert=True)
                return
        except Exception:
            answer('권한 확인 실패', alert=True)
            return
        import inactive_kick as _ik
        import threading
        action = parts[1] if len(parts) > 1 else ''
        arg = parts[2] if len(parts) > 2 else ''

        if action == 'rescan':
            answer('다시 스캔합니다…')
            try:
                import bot_commands as _bc
                _bc._run_inactive_menu(chat_id, clicker, force=True)
            except Exception as _re:
                logging.error(f"[IK rescan] {_re}")
            return

        if action == 'sel':
            name, cnt, samples, is_paid = _ik.room_brief(arg)
            if cnt <= 0:
                answer('대상이 없습니다 (이미 처리/활동 재개).', alert=True)
                return
            answer()
            if arg == 'all':
                body = '⚠️ <b>전체 ' + str(cnt) + '명</b>을 강퇴할까요?'
            else:
                warn = ' ⚠️유료방' if is_paid else ''
                smp = (chr(10) + '· ' + ', '.join(samples) + (' …' if cnt > len(samples) else '')) if samples else ''
                body = '<b>' + name + '</b>' + warn + ' · 미접속 ' + str(cnt) + '명을 강퇴할까요?' + smp
            send(body, markup={'inline_keyboard': [[
                {'text': '✅ 강퇴 실행', 'callback_data': 'IK|go|' + arg},
                {'text': '취소', 'callback_data': 'IK|x'}]]})
            return

        if action == 'x':
            answer('취소됨')
            edit('❌ 취소되었습니다.')
            return

        if action == 'go':
            answer('강퇴를 시작합니다…')
            edit('🧹 강퇴 진행 중…')
            def _kick_worker():
                try:
                    done, total, name = _ik.kick_cached(arg)
                    if total == 0:
                        txt = 'ℹ️ 대상이 없습니다 (이미 처리/활동 재개).'
                    elif done < total:
                        txt = ('✅ [' + str(name) + '] ' + str(done) + '명 강퇴 완료'
                               + ' (' + str(total - done) + '명은 활동재개/이미나감)')
                    else:
                        txt = '✅ [' + str(name) + '] ' + str(done) + '명 강퇴 완료'
                    self.listener_session.post(f"{base_url}/editMessageText",
                        json={'chat_id': chat_id, 'message_id': message_id, 'text': txt, 'parse_mode': 'HTML'}, timeout=10)
                except Exception as e:
                    logging.error(f"[IK go] {e}")
                    self.listener_session.post(f"{base_url}/sendMessage",
                        json={'chat_id': chat_id, 'text': '강퇴 중 오류: ' + mask_secrets(e)}, timeout=10)
            threading.Thread(target=_kick_worker, daemon=True).start()
            return

    def handle_callback(self, callback_q):
        cb_id = callback_q['id']
        data = callback_q['data']
        chat_id = callback_q['message']['chat']['id']
        message_id = callback_q['message']['message_id']

        parts = data.split('|')

        # PRO 채널 콜백 (승인/거절)
        if parts[0] == 'PRO':
            self._handle_pro_callback(cb_id, chat_id, message_id, parts)
            return

        # 유료방 입장 — 구매자가 방 선택 (ROOMSEL|room_id)
        if parts[0] == 'ROOMSEL':
            self._handle_room_select(cb_id, chat_id, message_id, callback_q, parts)
            return

        # 유료방 입장 — 어드민 승인/거절 (ROOM|approve|uid|room_id)
        if parts[0] == 'ROOM':
            self._handle_room_callback(cb_id, chat_id, message_id, parts)
            return

        # 미접속 강퇴 메뉴 (IK|room_id / IK|all / IK|allgo / IK|cancel)
        if parts[0] == 'IK':
            self._handle_ik_callback(cb_id, chat_id, message_id, callback_q, parts)
            return

        # 방관리 (RM|pg/room/st)
        if parts[0] == 'RM':
            self._handle_rm_callback(cb_id, chat_id, message_id, callback_q, parts)
            return

        # 광고 모더레이션 차단 (SPAM|ban/banall/ok)
        if parts[0] == 'SPAM':
            self._handle_spam_callback(cb_id, chat_id, message_id, callback_q, parts)
            return

        if len(parts) != 3 or parts[0] != "REP": return

        action_type = parts[1]
        report_id = parts[2]

        if report_id not in self.pending_reports:
            stock_api.send_telegram(chat_id, "❌ 만료되었거나 이미 처리된 제보입니다.")
            return

        report = self.pending_reports.pop(report_id)
        
        if action_type == "DEL":
            edit_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/editMessageText"
            payload = {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": f"🗑 제보가 거절(삭제)되었습니다.\n(내용: {html.escape(report['content'], quote=False)})",
                "parse_mode": "HTML"
            }
            self.listener_session.post(edit_url, json=payload)
            return

        tab_name = "일정" if action_type == "SCH" else "투자포인트"
        
        self.input_wait_list[chat_id] = {
            "tab": tab_name,
            "origin_msg_id": message_id,
            "report_data": report
        }
        
        display_tab_name = "일정" if tab_name == "일정" else "투자포인트"
        
        edit_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/editMessageText"
        payload = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": f"✏️ <b>[{display_tab_name}] 수정 등록 모드</b>\n\n구글 시트에 저장할 내용을 입력해주세요.\n(원문: <code>{html.escape(report['content'], quote=False)}</code>)",
            "parse_mode": "HTML"
        }
        self.listener_session.post(edit_url, json=payload)

    def telegram_listener(self):
        logging.info("👂 바티대리 리스너 대기 중")
        # 허용 방 목록은 self.allowed_configs — reload 콜백(_rebuild_room_maps)이 갱신

        while True:
            try:
                url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates"
                params = {
                    "timeout": 10,
                    "offset": self.last_update_id + 1,
                    "allowed_updates": ["message", "callback_query", "channel_post", "edited_message", "chat_member", "my_chat_member"]
                }
                res = self.listener_session.post(url, json=params, timeout=30)
                
                if res.status_code == 200:
                    updates = res.json().get("result", [])
                    for update in updates:
                        self.last_update_id = update["update_id"]
                        
                        if "callback_query" in update:
                            self.handle_callback(update["callback_query"])
                            continue

                        if "chat_member" in update:
                            self._handle_chat_member(update["chat_member"])
                            continue

                        if "my_chat_member" in update:
                            self._handle_my_chat_member(update["my_chat_member"])
                            continue

                        # 수정된 그룹 메시지 — 올린 뒤 링크를 넣는 광고 회피 차단(링크 검사만)
                        if "edited_message" in update:
                            _em = update["edited_message"]
                            if _em.get("chat", {}).get("type") in ("group", "supergroup"):
                                try:
                                    import spam_guard as _sg
                                    _sg.check_message(self, _em, edited=True)
                                except Exception as _sge:
                                    logging.warning(f"spam_guard 오류(수정 메시지): {_sge}")
                            continue

                        message = None
                        if "message" in update:
                            message = update["message"]
                        elif "channel_post" in update:
                            message = update["channel_post"]
                        else:
                            continue

                        chat_id = message.get("chat", {}).get("id")
                        user_name = message.get("from", {}).get("first_name", "Unknown")
                        text = message.get("text", "")
                        
                        if chat_id in self.input_wait_list:
                            self.process_admin_input(chat_id, text)
                            continue

                        if text.startswith("/제보"):
                            self.process_report(chat_id, message.get("message_id"), user_name, text)
                            continue

                        # ── 관리자: 그룹에서 답장+/차단 → 작성자 전체 차단 / 그 외 광고 모더레이션 ──
                        if message.get("chat", {}).get("type") in ("group", "supergroup"):
                            _gt = (message.get("text") or "").strip()
                            _gc = _gt.split()[0].split("@")[0].lower() if _gt else ""
                            if _gc in ("/차단", "/ban", "/차단해제", "/unban"):
                                try:
                                    self._handle_group_ban(message, _gc)
                                except Exception as _gbe:
                                    logging.error(f"[group-ban] {_gbe}")
                                continue
                            try:
                                import spam_guard as _sg
                                _sg.check_message(self, message)
                            except Exception as _sge:
                                logging.warning(f"spam_guard 오류: {_sge}")

                        # 1:1 DM의 봇 명령어(/start, /status, /myid)는 admin 계정 포함 항상 bot_commands로
                        # (admin chat_id가 allowed_configs에 잡혀 _handle을 건너뛰는 문제 방지)
                        if message.get("chat", {}).get("type") == "private" and \
                           text.startswith(("/start", "/status", "/myid")):
                            try:
                                import bot_commands as _bc
                                _bc._handle(update)
                            except Exception as _bce:
                                logging.debug(f"bot_commands handle 오류: {_bce}")
                            continue

                        matched_key = None
                        str_cid = str(chat_id)

                        if str_cid in self.allowed_configs: matched_key = str_cid
                        elif message.get("chat", {}).get("username"):
                            u_id = f"@{message['chat']['username']}"
                            if u_id in self.allowed_configs: matched_key = u_id
                            else:
                                for cfg in self.allowed_configs:
                                    if cfg.lower() == u_id.lower(): matched_key = cfg; break
                        
                        # ── 1:1 DM 처리 (구독 신청 / 봇 명령어) ──────────
                        if not matched_key:
                            if message.get("chat", {}).get("type") == "private":
                                try:
                                    import bot_commands as _bc
                                    _bc._handle(update)
                                except Exception as _bce:
                                    logging.debug(f"bot_commands handle 오류: {_bce}")
                            continue

                        words = text.split()
                        if not words:
                            continue
                        cmd_word = words[0]
                        if cmd_word in self.commands:
                            self.handle_command(chat_id, text, matched_key)
                            
                time.sleep(0.5)
            except Exception as e:
                logging.error(f"Listener Error: {e}")
                time.sleep(5)

    def run(self):
        # 재시작 공지 제거 — 워치독이 스레드를 되살릴 때마다 메인 공개 채널에 발송되던 스팸
        logging.info("🚀 바티대리 출근 완료")
        t = threading.Thread(target=self.monitoring_loop, daemon=True)
        t.start()
        self.telegram_listener()

if __name__ == "__main__":
    scanner = KisMyStockScanner()
    scanner.run()