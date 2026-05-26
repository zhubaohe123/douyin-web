import os
import asyncio
import base64
import json
import logging
import math
import random
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
# Setup logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("DouyinBrowserManager")

try:
    from patchright.async_api import async_playwright, Browser, BrowserContext, Page
    logger.info("Using patchright driver for stealth headless browser execution")
except ImportError:
    from playwright.async_api import async_playwright, Browser, BrowserContext, Page
    logger.warning("patchright module not found, falling back to standard playwright")
import db

# --- Stealth script path (puppeteer-extra-stealth full 180KB evasion bundle) ---
BASE_DIR = Path(__file__).parent.resolve()
STEALTH_JS_PATH = BASE_DIR / "stealth.min.js"

class DouyinBrowserManager:
    """
    Manages Playwright operations for Douyin web accounts,
    including capturing login QR codes, polling for login status,
    and automating video publishing on creator.douyin.com.
    """
    def __init__(self):
        # Keeps active login sessions in-memory: {session_id: {"browser": ..., "context": ..., "page": ..., "proxy": ...}}
        self.active_sessions: Dict[str, Dict[str, Any]] = {}
        self.playwright = None
        self.verification_codes: Dict[int, str] = {}

    def _calculate_bezier_point(self, p0: Tuple[float, float], p1: Tuple[float, float], p2: Tuple[float, float], p3: Tuple[float, float], t: float) -> Tuple[float, float]:
        """Calculates a coordinate point on a cubic Bezier curve at parameter t."""
        x = (1-t)**3 * p0[0] + 3*(1-t)**2 * t * p1[0] + 3*(1-t) * t**2 * p2[0] + t**3 * p3[0]
        y = (1-t)**3 * p0[1] + 3*(1-t)**2 * t * p1[1] + 3*(1-t) * t**2 * p2[1] + t**3 * p3[1]
        return x, y

    async def _move_mouse_humanlike(self, page, start_x: float, start_y: float, end_x: float, end_y: float, steps: int = 15):
        """Moves the browser mouse to target coordinates using a natural cubic Bezier curve."""
        p0 = (start_x, start_y)
        p3 = (end_x, end_y)
        
        dx = end_x - start_x
        dy = end_y - start_y
        
        # Generate two control points randomly offset to form a smooth curve
        p1 = (start_x + dx * random.uniform(0.1, 0.4), start_y + dy * random.uniform(0.1, 0.9))
        p2 = (start_x + dx * random.uniform(0.6, 0.9), start_y + dy * random.uniform(0.1, 0.9))
        
        points = []
        for i in range(steps + 1):
            t = i / steps
            # Easing cosine curve to simulate human deceleration
            t_eased = (1 - math.cos(t * math.pi)) / 2
            pt = self._calculate_bezier_point(p0, p1, p2, p3, t_eased)
            points.append(pt)
            
        # Move mouse through points sequence with small delay variations
        for x, y in points:
            await page.mouse.move(x, y)
            await asyncio.sleep(random.uniform(0.01, 0.02))

    async def _click_humanlike(self, page, locator):
        """Calculates coordinates, moves mouse dynamically via Bezier curve, and clicks natively (isTrusted = true)."""
        await locator.scroll_into_view_if_needed()
        await asyncio.sleep(random.uniform(0.4, 0.7)) # Micro-hesitation before action
        
        box = await locator.bounding_box()
        if not box:
            # Fallback click
            await locator.click()
            return
            
        # Random target coordinate inside the central 60% of the element (prevents edge click anomalies)
        target_x = box["x"] + box["width"] * random.uniform(0.2, 0.8)
        target_y = box["y"] + box["height"] * random.uniform(0.2, 0.8)
        
        # Initialize coordinates if page doesn't track them yet
        if not hasattr(page, "current_mouse_x"):
            page.current_mouse_x = random.randint(100, 800)
            page.current_mouse_y = random.randint(100, 600)
            await page.mouse.move(page.current_mouse_x, page.current_mouse_y)
            
        # Determine movement steps based on distance
        distance = math.sqrt((target_x - page.current_mouse_x)**2 + (target_y - page.current_mouse_y)**2)
        steps = max(10, min(25, int(distance / 30)))
        
        # Smooth slide
        await self._move_mouse_humanlike(page, page.current_mouse_x, page.current_mouse_y, target_x, target_y, steps)
        
        # Physical native click holding simulation
        await page.mouse.down()
        await asyncio.sleep(random.uniform(0.06, 0.18)) # Physical hold delay
        await page.mouse.up()
        
        # Record final coordinates
        page.current_mouse_x = target_x
        page.current_mouse_y = target_y

    async def ensure_playwright(self):
        """Ensures that the playwright instance is active."""
        if not self.playwright:
            self.playwright = await async_playwright().start()

    async def get_login_qrcode(self, session_id: str, proxy: Optional[Dict[str, Any]] = None) -> str:
        """
        Launches a headless browser, navigates to Douyin, triggers the login modal,
        captures a screenshot of the QR code, and returns it as a Base64 encoded string.
        """
        await self.ensure_playwright()
        logger.info(f"Generating login QR code for session {session_id} (Proxy: {proxy})")
        
        # Configure launch options (minimal to avoid detection)
        launch_args = [
            "--no-sandbox",
            "--disable-setuid-sandbox"
        ]
        
        # Create temp profile directory
        profile_dir = os.path.join(os.getcwd(), ".profiles", f"temp_login_{session_id}")
        os.makedirs(profile_dir, exist_ok=True)

        # Bind proxy if provided
        context_args = {
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "viewport": {"width": 1280, "height": 800},
            "locale": "zh-CN",
            "timezone_id": "Asia/Shanghai",
            "permissions": ["geolocation"]
        }
        if proxy and proxy.get("server"):
            context_args["proxy"] = proxy
            
        # Launch browser with persistent context using system Chrome (headless=False to support solving sliding puzzle verifications)
        context = await self.playwright.chromium.launch_persistent_context(
            user_data_dir=profile_dir,
            headless=False,
            channel="chrome",
            args=launch_args,
            ignore_default_args=["--enable-automation"],
            **context_args
        )
        await context.add_init_script(path=str(STEALTH_JS_PATH))
        # Override geolocation API to block Chrome geolocation permission prompts
        await context.add_init_script("""
            if (navigator.geolocation) {
                navigator.geolocation.getCurrentPosition = function(success, error, options) {
                    if (error) {
                        setTimeout(() => {
                            error({
                                code: 1,
                                message: "User denied Geolocation"
                            });
                        }, 10);
                    }
                };
                navigator.geolocation.watchPosition = function(success, error, options) {
                    if (error) {
                        setTimeout(() => {
                            error({
                                code: 1,
                                message: "User denied Geolocation"
                            });
                        }, 10);
                    }
                    return 1;
                };
            }
        """)
        page = context.pages[0] if context.pages else await context.new_page()
        
        # Save session references
        self.active_sessions[session_id] = {
            "context": context,
            "page": page,
            "proxy": proxy,
            "created_at": asyncio.get_event_loop().time()
        }
        
        # Navigate to Douyin
        try:
            logger.info("Navigating to Douyin homepage...")
            try:
                # 15s timeout is plenty for HTML and base scripts; we ignore media timeout
                await page.goto("https://www.douyin.com/", timeout=15000, wait_until="domcontentloaded")
            except Exception as e:
                logger.warning(f"Page goto timed out or had a warning, but proceeding to click login: {e}")
                
            await asyncio.sleep(1.5)
            
            # Click the main login button to open the login modal
            logger.info("Opening login popup...")
            login_clicked = False
            
            # Poll up to 5 seconds to ensure elements are ready
            for _ in range(10):
                for selector in ['header >> text=登录', 'text=登录', 'button:has-text("登录")', 'div:has-text("登录")']:
                    try:
                        el = page.locator(selector).first
                        if await el.is_visible():
                            await self._click_humanlike(page, el)
                            login_clicked = True
                            logger.info(f"Clicked login button with selector: {selector}")
                            break
                    except Exception:
                        continue
                if login_clicked:
                    break
                await asyncio.sleep(0.5)
            
            if not login_clicked:
                logger.warning("Could not click login button, checking if modal is already open...")
                
            # Wait for login modal containing QR code
            await asyncio.sleep(2)
            
            # Take screenshot of the QR code element
            qr_element = None
            for selector in [
                'div[data-e2e="qrcode-login-container"] img',
                'img[alt="二维码"]',
                'img[src*="data:image/png;base64"]',
                'img[src*="data:image/jpeg;base64"]',
                'div[class*="qrcode"] img',
                'canvas'
            ]:
                try:
                    loc = page.locator(selector).first
                    if await loc.is_visible():
                        qr_element = loc
                        logger.info(f"Located QR code element using: {selector}")
                        break
                except Exception:
                    continue
                    
            if qr_element:
                # Capture the QR code element directly
                screenshot_bytes = await qr_element.screenshot(timeout=5000)
            else:
                # Fallback: take screenshot of the login container card
                logger.info("QR image element not found, taking screenshot of login container...")
                container_element = None
                for selector in [
                    'div[data-e2e="qrcode-login-container"]',
                    'div:has-text("使用抖音 App 扫码")',
                    'div:has-text("扫码登录")',
                    '.login-portal-container',
                    '.dy-login-container'
                ]:
                    try:
                        loc = page.locator(selector).last
                        if await loc.is_visible():
                            container_element = loc
                            break
                    except Exception:
                        continue
                        
                if container_element:
                    screenshot_bytes = await container_element.screenshot(timeout=5000)
                else:
                    # Final fallback: screenshot the center of the viewport
                    logger.warning("Login container not found, screenshotting center of viewport...")
                    screenshot_bytes = await page.screenshot(
                        clip={"x": 440, "y": 150, "width": 400, "height": 450}
                    )
            
            # Encode to base64
            base64_image = base64.b64encode(screenshot_bytes).decode("utf-8")
            qr_data_url = f"data:image/png;base64,{base64_image}"
            if session_id in self.active_sessions:
                self.active_sessions[session_id]["qr_code"] = qr_data_url
            return qr_data_url
            
        except Exception as e:
            logger.error(f"Error generating login QR code: {e}")
            # Clean up on failure
            await self.close_session(session_id)
            raise e

    async def check_login_status(self, session_id: str) -> Dict[str, Any]:
        """
        Checks the status of the login session.
        If login cookies are detected, saves the account to DB and cleans up.
        """
        if session_id not in self.active_sessions:
            return {"status": "not_found", "message": "登录会话不存在或已过期"}
            
        session = self.active_sessions[session_id]
        context: BrowserContext = session["context"]
        page: Page = session["page"]
        proxy = session["proxy"]
        
        # Check session age (timeout after 3 minutes)
        age = asyncio.get_event_loop().time() - session["created_at"]
        if age > 180:
            await self.close_session(session_id)
            return {"status": "timeout", "message": "登录超时，二维码已失效"}
            
        try:
            # Check for critical login cookies in browser context
            cookies = await context.cookies()
            # Strict auth check: Only sessionid or sessionid_ss guarantees a successful login session!
            # Guest/anonymous visits will have other csrf and guard cookies set immediately, which we must ignore.
            has_session = any(c["name"] in ["sessionid", "sessionid_ss"] for c in cookies)
            
            if has_session:
                logger.info(f"Session {session_id} logged in successfully! Navigating to Creator Portal...")
                
                # Navigate to Creator Portal to ensure we are on creator.douyin.com domain where the profile API is valid
                try:
                    await page.goto("https://creator.douyin.com/creator-micro/content/upload", timeout=25000, wait_until="domcontentloaded")
                    await asyncio.sleep(2.5) # Let cookies and session settle
                except Exception as nav_ex:
                    logger.warning(f"Failed to navigate to Creator Portal during user extraction: {nav_ex}")
                
                # Fetch profile info inside the browser page context to bypass signature controls
                user_info = None
                try:
                    user_info = await page.evaluate("""async () => {
                        try {
                            const resp = await fetch('/web/api/media/user/info/');
                            const data = await resp.json();
                            if (data && data.user) {
                                return {
                                    nickname: data.user.nickname,
                                    avatar: data.user.avatar_thumb.url_list[0],
                                    sec_uid: data.user.sec_uid
                                };
                            }
                        } catch (e) {
                            console.error("Fetch profile failed", e);
                        }
                        return null;
                    }""")
                except Exception as ex:
                    logger.warning(f"Error evaluating self profile fetch: {ex}")
                    
                # DOM Fallbacks if internal API fetch fails
                nickname = "抖音账户"
                avatar = ""
                sec_uid = ""
                
                if user_info and user_info.get("sec_uid"):
                    nickname = user_info.get("nickname", "未知用户")
                    avatar = user_info.get("avatar", "")
                    sec_uid = user_info.get("sec_uid", "")
                else:
                    # Scrape DOM to get nickname & avatar
                    logger.info("API fetch user profile failed, falling back to DOM scraping...")
                    try:
                        # Search for avatar image globally
                        avatar_el = page.locator('img[class*="avatar"], img[src*="avatar"]').first
                        if await avatar_el.count() > 0:
                            avatar = await avatar_el.get_attribute("src") or ""
                            
                        # Search for nickname using specific selectors to avoid sidebar menu collision
                        nickname_el = page.locator('[class*="nickname"], [class*="user-name"], [class*="user_name"]').first
                        if await nickname_el.count() > 0:
                            nickname = await nickname_el.inner_text()
                            
                        # If scraped nickname is too long or contains menu indicators (including "我的"), use default
                        if not nickname or nickname == "我的" or any(indicator in nickname for indicator in ["作品", "合集", "数据", "首页", "我的", "导航", "通知", "私信", "投稿", "抖音", "账户"]):
                            nickname = "抖音账户"
                    except Exception as ex:
                        logger.error(f"DOM scraping user details failed: {ex}")
                        
                    # Extract sec_uid from cookies or generate fallback
                    for c in cookies:
                        if c["name"] == "passport_csrf_token_default" or c["name"] == "sid_guard":
                            sec_uid = c["value"][:32]
                            break
                    if not sec_uid:
                        import time
                        sec_uid = f"fallback_{int(time.time())}"
                
                # Save to database
                account_id = db.add_or_update_account(
                    nickname=nickname,
                    avatar=avatar,
                    sec_uid=sec_uid,
                    cookies=cookies,
                    proxy=proxy,
                    status="active"
                )
                
                # Close browser session
                await self.close_session(session_id)
                logger.info(f"Account '{nickname}' (ID: {account_id}) saved and active!")
                
                # Rename the temporary profile to permanent profile
                try:
                    import shutil
                    temp_dir = os.path.join(os.getcwd(), ".profiles", f"temp_login_{session_id}")
                    permanent_dir = os.path.join(os.getcwd(), ".profiles", f"profile_{account_id}")
                    if os.path.exists(permanent_dir):
                        shutil.rmtree(permanent_dir)
                    if os.path.exists(temp_dir):
                        os.rename(temp_dir, permanent_dir)
                        logger.info(f"Profile directory renamed from temp_login_{session_id} to profile_{account_id}")
                except Exception as dir_err:
                    logger.error(f"Failed to rename profile directory: {dir_err}")
                    
                return {"status": "success", "nickname": nickname, "avatar": avatar}
                
            # Check if QR code has expired on page
            expired = False
            for selector in ['text=二维码已失效', 'text=点击刷新', 'text=已失效']:
                try:
                    if await page.locator(selector).first.is_visible():
                        expired = True
                        break
                except Exception:
                    continue
                    
            if expired:
                logger.info(f"QR code expired for session {session_id}. Attempting to refresh...")
                refreshed = False
                for selector in ['text=点击刷新', 'text=二维码已失效', 'div[class*="refresh"]', 'div[class*="expired"]']:
                    try:
                        el = page.locator(selector).first
                        if await el.count() > 0 and await el.is_visible():
                            await self._click_humanlike(page, el)
                            await asyncio.sleep(2)
                            refreshed = True
                            break
                    except Exception:
                        continue
                        
                if refreshed:
                    # Capture the new QR code
                    qr_element = None
                    for selector in [
                        'div[data-e2e="qrcode-login-container"] img',
                        'img[alt="二维码"]',
                        'img[src*="data:image/png;base64"]',
                        'img[src*="data:image/jpeg;base64"]',
                        'div[class*="qrcode"] img',
                        'canvas'
                    ]:
                        try:
                            loc = page.locator(selector).first
                            if await loc.is_visible():
                                qr_element = loc
                                break
                        except Exception:
                            continue
                            
                    if qr_element:
                        screenshot_bytes = await qr_element.screenshot(timeout=5000)
                    else:
                        screenshot_bytes = await page.screenshot(
                            clip={"x": 440, "y": 150, "width": 400, "height": 450}
                        )
                    base64_image = base64.b64encode(screenshot_bytes).decode("utf-8")
                    new_qr_code = f"data:image/png;base64,{base64_image}"
                    self.active_sessions[session_id]["qr_code"] = new_qr_code
                    logger.info(f"QR code refreshed successfully for session {session_id}")
                    return {"status": "scanning", "qr_code": new_qr_code, "refreshed": True}
                else:
                    await self.close_session(session_id)
                    return {"status": "expired", "message": "二维码已失效，自动刷新失败"}
                    
            # Return current session qr_code if available (for UI refresh)
            current_qr = self.active_sessions[session_id].get("qr_code")
            return {"status": "scanning", "qr_code": current_qr}
            
        except Exception as e:
            logger.error(f"Error checking login status: {e}")
            await self.close_session(session_id)
            return {"status": "failed", "message": str(e)}

    async def close_session(self, session_id: str):
        """Closes a specific active login session."""
        if session_id in self.active_sessions:
            session = self.active_sessions[session_id]
            try:
                if "page" in session and session["page"]:
                    await session["page"].close()
            except Exception:
                pass
            try:
                if "context" in session and session["context"]:
                    await session["context"].close()
            except Exception:
                pass
            del self.active_sessions[session_id]
            logger.info(f"Closed login session {session_id}")

    async def cleanup_all_sessions(self):
        """Closes all active login sessions."""
        session_ids = list(self.active_sessions.keys())
        for sid in session_ids:
            await self.close_session(sid)
        if self.playwright:
            await self.playwright.stop()
            self.playwright = None

    async def _dismiss_modals(self, page: Page, task_id: Optional[int] = None):
        """
        Scans the page for common overlay modal buttons (like 'I know', 'Agree', 'Confirm')
        and automatically clicks them to prevent them from blocking the user interaction.
        """
        for text in ["我知道了", "同意并继续", "确认", "确定", "同意", "好的", "暂不", "跳过"]:
            try:
                # Find all buttons with this text that are visible and enabled
                btn = page.get_by_role("button", name=text).first
                if await btn.count() > 0 and await btn.is_visible() and await btn.is_enabled():
                    logger.info(f"Dismissing pop-up modal overlay by clicking: '{text}'")
                    if task_id:
                        db.add_task_log(task_id, f"⚙️ 检测到引导弹窗，自动点击：【{text}】")
                    await self._click_humanlike(page, btn)
                    await asyncio.sleep(1.5)
            except Exception as ex:
                logger.debug(f"Dismiss modal error for text '{text}': {ex}")
        await self._close_guide_overlay(page, task_id)

    async def _close_guide_overlay(self, page: Page, task_id: Optional[int] = None):
        """
        Automatically dismisses newcomer/tutorial onboarding guide tooltips
        which could intercept click events on publishing buttons.
        """
        guide_selectors = [
            'div[role="alertdialog"]',
            'div[class*="guide-"]',
            'div[class*="popover-"] button',
            'div[class*="tooltip"]',
            'button:has-text("跳过")',
            '.semi-portal button:has-text("确定")'
        ]
        for selector in guide_selectors:
            try:
                el = page.locator(selector).first
                if await el.count() > 0 and await el.is_visible():
                    logger.info(f"Dismissing onboarding guide overlay: '{selector}'")
                    if task_id:
                        db.add_task_log(task_id, f"⚙️ 检测到新手引导遮罩，自动关闭：【{selector}】")
                    if await el.is_enabled():
                        await self._click_humanlike(page, el)
                    else:
                        close_btn = el.locator('button, [class*="close"], [class*="skip"]').first
                        if await close_btn.count() > 0:
                            await self._click_humanlike(page, close_btn)
                    await asyncio.sleep(1.0)
            except Exception as ex:
                logger.debug(f"Dismiss guide overlay error for selector '{selector}': {ex}")

    async def _detect_and_wait_for_captcha(self, page: Page, task_id: int, nickname: str, timeout_sec: int = 90) -> bool:
        """
        检测页面是否弹出滑块验证码或安全验证。如果检测到，则暂停任务，并在日志中提醒用户手动完成，
        然后在后台以 2 秒间隔轮询，直到验证码消失或超时。
        """
        captcha_selectors = [
            '#captcha-sdk',
            '.captcha_container',
            'div[class*="captcha"]',
            'div[id*="captcha"]',
            'iframe[src*="captcha"]',
            'text=拖动下方滑块',
            'text=点击每个',
            'text=安全验证',
            'text=请完成下方验证'
        ]
        
        is_captcha_visible = False
        detected_selector = ""
        for selector in captcha_selectors:
            try:
                el = page.locator(selector).first
                if await el.count() > 0 and await el.is_visible():
                    is_captcha_visible = True
                    detected_selector = selector
                    break
            except Exception:
                continue
                
        if not is_captcha_visible:
            return False
            
        db.add_task_log(task_id, f"⚠️ 账号【{nickname}】: ⚡ 检测到人机验证/滑动拼图弹出！请立刻在弹出的 Chrome 浏览器窗口中手动完成验证。系统将挂起并等待您的操作...")
        
        # Poll to wait for the captcha to disappear
        for sec in range(0, timeout_sec, 2):
            await asyncio.sleep(2)
            still_visible = False
            for selector in captcha_selectors:
                try:
                    el = page.locator(selector).first
                    if await el.count() > 0 and await el.is_visible():
                        still_visible = True
                        break
                except Exception:
                    continue
            if not still_visible:
                db.add_task_log(task_id, f"🎉 账号【{nickname}】: 检测到验证码已消失，系统正在继续执行...")
                return True
                
        # If we reach here, it timed out
        db.add_task_log(task_id, f"❌ 账号【{nickname}】: 人机验证码超时未完成（限时 {timeout_sec} 秒），发布任务已中断。")
        raise Exception("人机验证/滑动拼图超时未完成")

    def _get_upload_timeout_seconds(self, video_path: str) -> int:
        """Scale upload wait time for large videos instead of using a fixed short timeout."""
        try:
            size_mb = os.path.getsize(video_path) / (1024 * 1024)
        except OSError:
            size_mb = 0
        return int(max(600, min(3600, size_mb * 8)))

    async def _wait_for_publish_editor_page(self, page: Page, timeout_sec: int) -> bool:
        deadline = asyncio.get_event_loop().time() + timeout_sec
        publish_url_markers = (
            "/creator-micro/content/publish",
            "/creator-micro/content/post/video",
        )

        while asyncio.get_event_loop().time() < deadline:
            if any(marker in page.url for marker in publish_url_markers):
                return True
            try:
                await page.wait_for_url("**/creator-micro/content/publish?**", timeout=3000)
                return True
            except Exception:
                try:
                    await page.wait_for_url("**/creator-micro/content/post/video?**", timeout=3000)
                    return True
                except Exception:
                    await asyncio.sleep(0.5)
        return False

    async def _retry_failed_upload(self, page: Page, video_path: str) -> bool:
        upload_inputs = [
            page.locator('div.progress-div [class^="upload-btn-input"]').first,
            page.locator('input[type="file"]').first,
        ]
        for upload_input in upload_inputs:
            try:
                if await upload_input.count():
                    await upload_input.set_input_files(video_path)
                    return True
            except Exception as retry_err:
                logger.debug(f"Upload retry selector failed: {retry_err}")
        return False

    async def _get_upload_state(self, page: Page) -> Dict[str, Any]:
        return await page.evaluate("""() => {
            const text = document.body ? document.body.innerText : "";
            const hasUploadingText = /上传中|正在上传|上传进度|解析中|处理中|转码中|校验中/.test(text);
            const hasCompleteText = /上传成功|上传已完成|上传完成|上传完毕/.test(text);
            const hasFailureText = /上传失败|上传出错|格式不支持|文件过大/.test(text);
            const progressMatches = Array.from(text.matchAll(/(\\d{1,3})\\s*%/g))
                .map(match => Number(match[1]))
                .filter(value => Number.isFinite(value));
            const maxProgress = progressMatches.length ? Math.max(...progressMatches) : null;
            const publishButtons = Array.from(document.querySelectorAll('button'))
                .filter(button => (button.innerText || '').includes('发布'));
            const publishEnabled = publishButtons.some(button =>
                !button.disabled &&
                button.getAttribute('aria-disabled') !== 'true' &&
                !String(button.className).includes('disabled')
            );
            return {
                hasUploadingText,
                hasCompleteText,
                hasFailureText,
                maxProgress,
                publishEnabled,
                hasEditor: /简介|添加作品简介|作品描述/.test(text),
                hasReuploadEntry: Array.from(document.querySelectorAll('[class^="long-card"], div.progress-div'))
                    .some(element => (element.innerText || '').includes('重新上传'))
            };
        }""")

    async def _wait_for_upload_complete(self, page: Page, task_id: int, account_id: int, nickname: str, video_path: str, is_note: bool = False) -> bool:
        if is_note:
            timeout_sec = 180
            poll_interval = 2
            db.add_task_log(task_id, f"账号【{nickname}】: 检测为图文发布，正在等待图片解析上传...")
            for _ in range(0, timeout_sec, poll_interval):
                await asyncio.sleep(poll_interval)
                current_url = page.url
                if "login" in current_url or await page.locator("text=扫码登录").first.is_visible() or await page.locator("text=快捷登录").first.is_visible():
                    db.add_task_log(task_id, f"账号【{nickname}】: ❌ 图文上传过程中检测到 Cookies 已过期或失效！")
                    db.update_account_status(account_id, "expired")
                    return False
                    
                await self._detect_and_wait_for_captcha(page, task_id, nickname)
                
                if "post/image" in page.url:
                    db.add_task_log(task_id, f"账号【{nickname}】: 图文素材上传解析已完成，准备进行文本配置。")
                    return True
                
                title_input = page.locator('input[placeholder*="作品标题"], input[placeholder*="填写作品标题"]').first
                if await title_input.count() > 0 and await title_input.is_visible():
                    db.add_task_log(task_id, f"账号【{nickname}】: 检测到作品标题输入框，图文素材已就绪。")
                    return True
            db.add_task_log(task_id, f"账号【{nickname}】: ❌ 图文素材上传超时，未能进入图文编辑页面。")
            return False

        timeout_sec = self._get_upload_timeout_seconds(video_path)
        poll_interval = 2
        stable_ready_checks = 0
        last_logged_progress = -1
        retry_count = 0
        db.add_task_log(task_id, f"账号【{nickname}】: 已按视频体积设置上传等待上限 {timeout_sec} 秒，确认完成前不会进入发布核验流程。")

        reached_editor = await self._wait_for_publish_editor_page(page, timeout_sec)
        if not reached_editor:
            db.add_task_log(task_id, f"账号【{nickname}】: ❌ 视频上传后未能进入发布编辑页，停止后续发布流程。")
            return False
        db.add_task_log(task_id, f"账号【{nickname}】: 已进入发布编辑页，继续等待视频上传卡片完成。")

        for _ in range(0, timeout_sec, poll_interval):
            await asyncio.sleep(poll_interval)

            current_url = page.url
            if "login" in current_url or await page.locator("text=扫码登录").first.is_visible() or await page.locator("text=快捷登录").first.is_visible():
                db.add_task_log(task_id, f"账号【{nickname}】: ❌ 视频上传过程中检测到 Cookies 已过期或失效！")
                db.update_account_status(account_id, "expired")
                return False

            await self._detect_and_wait_for_captcha(page, task_id, nickname)
            try:
                state = await self._get_upload_state(page)
            except Exception as state_err:
                logger.warning(f"Failed to inspect upload state for account {nickname}: {state_err}")
                continue

            progress = state.get("maxProgress")
            if isinstance(progress, (int, float)) and progress >= 0:
                progress_bucket = int(progress // 10) * 10
                if progress_bucket > last_logged_progress and progress_bucket < 100:
                    last_logged_progress = progress_bucket
                    db.add_task_log(task_id, f"账号【{nickname}】: 视频上传进度约 {int(progress)}%，继续等待完成确认...")

            if state.get("hasFailureText"):
                if retry_count < 1 and await self._retry_failed_upload(page, video_path):
                    retry_count += 1
                    stable_ready_checks = 0
                    last_logged_progress = -1
                    db.add_task_log(task_id, f"账号【{nickname}】: 检测到上传失败，已参考稳定上传流程自动重试第 {retry_count} 次。")
                    continue
                db.add_task_log(task_id, f"账号【{nickname}】: ❌ 页面提示视频上传失败，请检查视频格式、大小或网络状态。")
                return False

            explicit_complete = state.get("hasReuploadEntry") or state.get("hasCompleteText") or (progress == 100 and not state.get("hasUploadingText"))
            stable_ready = (
                state.get("publishEnabled") and
                state.get("hasEditor") and
                not state.get("hasUploadingText")
            )

            if explicit_complete or stable_ready:
                stable_ready_checks += 1
            else:
                stable_ready_checks = 0

            if stable_ready_checks >= 3:
                db.add_task_log(task_id, f"账号【{nickname}】: 已连续确认上传完成状态，准备进入文案配置。")
                return True

        db.add_task_log(task_id, f"账号【{nickname}】: ❌ 视频上传超时，等待 {timeout_sec} 秒仍未检测到完成确认。")
        return False

    # --- VIDEO PUBLISHING AUTOMATION ---

    async def publish_video(self, account_id: int, video_path: str, title: str, task_id: int, settings: Optional[dict] = None) -> Tuple[bool, str]:
        """
        Performs the complete video uploading & publishing flow for a single account
        using Playwright, loaded cookies, and optional account proxy.
        """
        await self.ensure_playwright()
        account = db.get_account(account_id)
        if not account:
            return False, "账号在数据库中不存在"
            
        nickname = account["nickname"]
        cookies = account["cookies"]
        proxy = account["proxy"]
        
        # Query job_id immediately to track visualization steps
        job_id = None
        try:
            conn = db.get_db_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM publish_jobs WHERE task_id = ? AND account_id = ?", (task_id, account_id))
            row = cursor.fetchone()
            if row:
                job_id = row[0]
            conn.close()
        except Exception as ex:
            logger.error(f"Failed to query job_id from SQLite at startup: {ex}")
            
        if job_id:
            db.update_publish_job_step(job_id, "init")
            
        db.add_task_log(task_id, f"账号【{nickname}】: 开始初始化浏览器上下文...")
        
        launch_args = [
            "--no-sandbox",
            "--disable-setuid-sandbox"
        ]
        
        browser = None
        context = None
        page = None
        
        try:
            # Set up proxy options if configured
            context_args = {
                "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                "viewport": {"width": 1280, "height": 800},
                "locale": "zh-CN",
                "timezone_id": "Asia/Shanghai",
                "permissions": ["geolocation"]
            }
            if proxy and proxy.get("server"):
                context_args["proxy"] = proxy
                db.add_task_log(task_id, f"账号【{nickname}】: 使用代理 IP: {proxy.get('server')}")
            else:
                db.add_task_log(task_id, f"账号【{nickname}】: 未配置代理，使用本地网络出口")
                
            # Create user data profile directory for this account
            profile_dir = os.path.join(os.getcwd(), ".profiles", f"profile_{account_id}")
            os.makedirs(profile_dir, exist_ok=True)
            
            # Build storage_state file from DB cookies for patchright context
            storage_state_dir = os.path.join(os.getcwd(), ".storage_states")
            os.makedirs(storage_state_dir, exist_ok=True)
            storage_state_file = os.path.join(storage_state_dir, f"account_{account_id}.json")
            storage_state_data = {"cookies": cookies, "origins": []}
            with open(storage_state_file, "w", encoding="utf-8") as f:
                json.dump(storage_state_data, f, ensure_ascii=False)
            
            # Launch persistent context with retry on lock
            context = None
            for attempt in range(1, 4):
                try:
                    context = await self.playwright.chromium.launch_persistent_context(
                        user_data_dir=profile_dir,
                        headless=settings.get("headless", False) if settings else False,
                        channel="chrome",
                        args=launch_args,
                        ignore_default_args=["--enable-automation"],
                        **context_args
                    )
                    break
                except Exception as le:
                    if "lock" in str(le).lower() or "use" in str(le).lower() or "close" in str(le).lower():
                        db.add_task_log(task_id, f"⚠️ 账号【{nickname}】: 个人数据目录被锁定，正在重试启动浏览器 (第 {attempt} 次)...")
                        await asyncio.sleep(2)
                    else:
                        raise le
                        
            if not context:
                raise Exception("个人数据目录已被锁定，请确保没有其他发布或健康检测任务正在运行。")
                
            await context.add_init_script(path=str(STEALTH_JS_PATH))
            # Override geolocation API to block Chrome geolocation permission prompts
            await context.add_init_script("""
                if (navigator.geolocation) {
                    navigator.geolocation.getCurrentPosition = function(success, error, options) {
                        if (error) {
                            setTimeout(() => {
                                error({
                                    code: 1,
                                    message: "User denied Geolocation"
                                });
                            }, 10);
                        }
                    };
                    navigator.geolocation.watchPosition = function(success, error, options) {
                        if (error) {
                            setTimeout(() => {
                                error({
                                    code: 1,
                                    message: "User denied Geolocation"
                                });
                            }, 10);
                        }
                        return 1;
                    };
                }
            """)
            page = context.pages[0] if context.pages else await context.new_page()
            
            # Load account cookies via storage_state injection
            await context.add_cookies(cookies)
            db.add_task_log(task_id, f"账号【{nickname}】: 已成功注入登录 Cookies (storage_state) 并挂载本地 Browser Profile 缓存")
            
            # Navigate to Douyin Creator upload page with retry
            if job_id:
                db.update_publish_job_step(job_id, "navigating")
            db.add_task_log(task_id, f"账号【{nickname}】: 正在导航至创作者中心上传页面...")
            
            nav_success = False
            for attempt in range(1, 4):
                try:
                    await page.goto("https://creator.douyin.com/creator-micro/content/upload", timeout=45000, wait_until="domcontentloaded")
                    nav_success = True
                    break
                except Exception as ne:
                    db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 页面加载尝试第 {attempt} 次失败: {str(ne)}")
                    if attempt < 3:
                        await asyncio.sleep(3)
                        
            if not nav_success:
                raise Exception("导航至创作者中心上传页面超时或失败，请检查网络或代理连接")
                
            await asyncio.sleep(4)
            await self._dismiss_modals(page, task_id)
            
            # Check for early captcha slider
            await self._detect_and_wait_for_captcha(page, task_id, nickname)
            
            # Check for redirect to login page (which indicates expired cookies)
            current_url = page.url
            if "login" in current_url or await page.locator("text=扫码登录").first.is_visible() or await page.locator("text=快捷登录").first.is_visible():
                db.add_task_log(task_id, f"账号【{nickname}】: ❌ 检测到 Cookies 已过期或失效，已自动退出！")
                db.update_account_status(account_id, "expired")
                return False, "登录 Cookies 已过期或失效，请在后台重新扫码登录"
                
            db.add_task_log(task_id, f"账号【{nickname}】: 登录验证成功！正在准备文件上传...")
            
            if settings is None:
                settings = {}
            is_note = settings.get("publish_type") == "note"

            # Perform file upload
            if job_id:
                db.update_publish_job_step(job_id, "uploading")

            if is_note:
                image_paths = [p.strip() for p in video_path.split(",") if p.strip()]
                db.add_task_log(task_id, f"账号【{nickname}】: 正在切换为图文发布模式，传输 {len(image_paths)} 张图片...")
                # Click the "发布图文" tab
                tab_note = page.get_by_text("发布图文", exact=True).first
                if await tab_note.count() > 0 and await tab_note.is_visible():
                    await self._click_humanlike(page, tab_note)
                    await asyncio.sleep(1.5)
                # Upload files
                file_input = page.locator("div[class^='container'] input[accept*='image']").first
                if not await file_input.count():
                    file_input = page.locator('input[type="file"][accept*="image"]').first
                if not await file_input.count():
                    file_input = page.locator('input[type="file"]').first
                await file_input.set_input_files(image_paths)
                db.add_task_log(task_id, f"账号【{nickname}】: 图文图片素材传输中...")
                upload_success = await self._wait_for_upload_complete(page, task_id, account_id, nickname, video_path, is_note=True)
            else:
                # Wait for file input element to load
                file_input = page.locator('input[type="file"]').first
                try:
                    await file_input.wait_for(state="attached", timeout=15000)
                except Exception:
                    file_input = page.locator('input[type="file"]').first
                    await file_input.wait_for(state="attached", timeout=10000)
                db.add_task_log(task_id, f"账号【{nickname}】: 正在传输视频文件：{os.path.basename(video_path)}")
                await file_input.set_input_files(video_path)
                db.add_task_log(task_id, f"账号【{nickname}】: 视频文件上传中，等待服务器响应...")
                upload_success = await self._wait_for_upload_complete(page, task_id, account_id, nickname, video_path, is_note=False)

            if not upload_success:
                return False, "文件上传未完成或上传失败，未进入发布核验流程"

            if job_id:
                db.update_publish_job_step(job_id, "editing")
            db.add_task_log(task_id, f"账号【{nickname}】: 上传完毕！正在配置标题与话题...")
            await self._dismiss_modals(page, task_id)
            
            if settings is None:
                settings = {}

            # 1. 作品标题与描述
            post_title = settings.get("title", "").strip() or title
            post_desc = settings.get("description", "").strip() or title

            # 如果页面有独立的“作品标题”输入框，先填写标题
            try:
                title_input = page.locator('input[placeholder*="作品标题"], input[placeholder*="填写作品标题"]').first
                if await title_input.count() > 0 and await title_input.is_visible():
                    await self._click_humanlike(page, title_input)
                    await page.keyboard.press("Control+A")
                    await page.keyboard.press("Backspace")
                    await title_input.type(post_title[:30], delay=50)
                    db.add_task_log(task_id, f"账号【{nickname}】: 已设置作品标题：【{post_title[:30]}】")
            except Exception as e:
                logger.error(f"Error setting separate title: {e}")

            # 填写作品描述/简介
            editor = None
            for selector in [
                'div[role="textbox"]',
                'div.public-DraftEditor-content',
                'div[class*="editor"]',
                'textarea[placeholder*="简介"]',
                'div[placeholder*="简介"]',
                'textarea[placeholder*="添加作品简介"]',
                'div[placeholder*="添加作品简介"]'
            ]:
                try:
                    loc = page.locator(selector).first
                    if await loc.is_visible():
                        editor = loc
                        logger.info(f"Located description editor using: {selector}")
                        break
                except Exception:
                    continue
                    
            if not editor:
                db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 未能精确定位到简介输入框，尝试使用万能输入...")
                await page.keyboard.press("Tab")
                await asyncio.sleep(1)
            else:
                await self._click_humanlike(page, editor)
                await asyncio.sleep(0.5)
                await page.keyboard.press("Control+A")
                await page.keyboard.press("Backspace")
                await asyncio.sleep(0.5)
                # Humanlike typing with hashtag suggestion selection
                import re
                parts = re.split(r'(#\w+)', post_desc)
                for part in parts:
                    if not part:
                        continue
                    if part.startswith('#'):
                        tag_name = part[1:]
                        await page.keyboard.type(f" #{tag_name}")
                        await asyncio.sleep(1.0) # wait for suggestion box
                        option = page.locator('div[role="listbox"] div[role="option"]').first
                        if await option.count() > 0 and await option.is_visible():
                            await self._click_humanlike(page, option)
                        else:
                            await page.keyboard.press("Space")
                        await asyncio.sleep(0.5)
                    else:
                        await page.keyboard.type(part)
                        await asyncio.sleep(0.2)
                await asyncio.sleep(1)
                db.add_task_log(task_id, f"账号【{nickname}】: 已设置作品描述内容与话题标签。")

            # 2. 设置自定义封面
            cover_image_path = settings.get("cover_image_path")
            if not is_note and cover_image_path and os.path.exists(cover_image_path):
                db.add_task_log(task_id, f"账号【{nickname}】: 检测到自定义封面图片，开始配置...")
                cover_btn = None
                for selector in ['text="选择封面"', 'text="设置封面"', 'text="修改封面"', 'div:has-text("选择封面")', 'div:has-text("设置封面")']:
                    try:
                        loc = page.locator(selector).first
                        if await loc.count() > 0 and await loc.is_visible():
                            cover_btn = loc
                            break
                    except Exception:
                        continue
                
                if cover_btn:
                    try:
                        await self._click_humanlike(page, cover_btn)
                        await asyncio.sleep(3)
                        
                        # 查找模态框里的文件上传 input
                        cover_upload_input = page.locator('div[class*="modal"] input[type="file"]').first
                        if not await cover_upload_input.count():
                            cover_upload_input = page.locator('input[type="file"]').last
                            
                        if await cover_upload_input.count() > 0:
                            await cover_upload_input.set_input_files(cover_image_path)
                            await asyncio.sleep(4)
                            
                            # 点击“完成”或“确定”保存封面
                            confirm_btn = None
                            for selector in ['div[class*="modal"] button:has-text("完成")', 'button:has-text("完成")', 'button:has-text("确定")', 'div[class*="modal"] button:has-text("确定")']:
                                try:
                                    loc = page.locator(selector).first
                                    if await loc.count() > 0 and await loc.is_visible() and await loc.is_enabled():
                                        confirm_btn = loc
                                        break
                                except Exception:
                                    continue
                            if confirm_btn:
                                await self._click_humanlike(page, confirm_btn)
                                await asyncio.sleep(2)
                                db.add_task_log(task_id, f"账号【{nickname}】: 自定义封面已上传并应用成功！")
                            else:
                                db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 未能找到封面裁切完成按钮，尝试回车键确认...")
                                await page.keyboard.press("Enter")
                                await asyncio.sleep(2)
                        else:
                            db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 未能定位到封面模态框的文件上传 input。")
                    except Exception as ce:
                        db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 自定义封面上传发生异常: {str(ce)}")
                else:
                    db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 页面上没有找到【设置封面】按钮。")

            # 3. 添加合集
            collection_name = settings.get("collection", "").strip()
            if collection_name:
                db.add_task_log(task_id, f"账号【{nickname}】: 开始检索并设置视频合集：【{collection_name}】...")
                col_btn = page.locator('div:has-text("添加合集")').locator('.semi-select').first
                if not await col_btn.count():
                    col_btn = page.locator('.semi-select[placeholder*="合集"]').first
                if not await col_btn.count():
                    col_btn = page.locator('text="请选择合集"').first
                
                if await col_btn.count() > 0:
                    try:
                        await self._click_humanlike(page, col_btn)
                        await asyncio.sleep(2)
                        search_input = page.locator('input[placeholder*="搜索"]').first
                        if await search_input.count() > 0 and await search_input.is_visible():
                            await search_input.type(collection_name)
                            await asyncio.sleep(1.5)
                        else:
                            await page.keyboard.type(collection_name)
                            await asyncio.sleep(1.5)
                            
                        option = page.locator(f'div[role="listbox"] div[role="option"]:has-text("{collection_name}")').first
                        if not await option.count():
                            option = page.locator('div[role="listbox"] div[role="option"]').first
                            
                        if await option.count() > 0:
                            await self._click_humanlike(page, option)
                            await asyncio.sleep(1)
                            db.add_task_log(task_id, f"账号【{nickname}】: 已成功选择合集：【{collection_name}】")
                        else:
                            db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 检索不到合集【{collection_name}】，跳过设置。")
                            await page.keyboard.press("Escape")
                    except Exception as col_err:
                        db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 设置合集出错: {str(col_err)}")
                        await page.keyboard.press("Escape")
                else:
                    db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 无法找到“添加合集”下拉项，跳过。")

            # 4. 自主声明
            decl = settings.get("declaration", "none")
            if decl != "none":
                db.add_task_log(task_id, f"账号【{nickname}】: 正在设置自主声明/AI内容声明...")
                
                ai_switch_clicked = False
                if decl == "ai":
                    ai_switch = None
                    for selector in ['text="视频由AI生成"', 'text="人工智能生成"', 'text="AI内容声明"', 'span:has-text("视频由AI生成")']:
                        try:
                            loc = page.locator(selector).first
                            if await loc.count() > 0 and await loc.is_visible():
                                ai_switch = loc
                                break
                        except Exception:
                            continue
                    
                    if ai_switch:
                        try:
                            parent_div = ai_switch.locator("xpath=..").locator(".semi-switch").first
                            if not await parent_div.count():
                                parent_div = ai_switch.locator("xpath=ancestor::div[contains(@class, 'switch') or *[contains(@class, 'switch')]]").first
                            
                            if await parent_div.count() > 0:
                                checked_status = await parent_div.get_attribute("class") or ""
                                if "checked" not in checked_status:
                                    await self._click_humanlike(page, parent_div)
                                    await asyncio.sleep(1)
                                    db.add_task_log(task_id, f"账号【{nickname}】: 已勾选【视频由AI生成】开关！")
                                else:
                                    db.add_task_log(task_id, f"账号【{nickname}】: 【视频由AI生成】已处于开启状态。")
                                ai_switch_clicked = True
                        except Exception as e:
                            logger.error(f"Error toggling AI switch: {e}")
                
                if not ai_switch_clicked:
                    select_el = page.locator('div:has-text("自主声明")').locator('.semi-select').first
                    if not await select_el.count():
                        select_el = page.locator('.semi-select[placeholder*="自主声明"]').first
                    if not await select_el.count():
                        select_el = page.locator('text="请选择自主声明"').first
                        
                    if await select_el.count() > 0:
                        try:
                            await self._click_humanlike(page, select_el)
                            await asyncio.sleep(2)
                            
                            target_text = "原创" if decl == "original" else "广告" if decl == "ad" else "AI"
                            option = page.locator(f'div[role="listbox"] div[role="option"]:has-text("{target_text}")').first
                            if not await option.count():
                                option = page.locator('div[role="listbox"] div[role="option"]').first
                                
                            if await option.count() > 0:
                                await self._click_humanlike(page, option)
                                await asyncio.sleep(1)
                                db.add_task_log(task_id, f"账号【{nickname}】: 自主声明已被设置为【{target_text}】。")
                            else:
                                db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 无法在声明选项中找到【{target_text}】。")
                                await page.keyboard.press("Escape")
                        except Exception as decl_err:
                            db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 设置自主声明出错: {str(decl_err)}")
                            await page.keyboard.press("Escape")

            # 5. 地理位置/添加标签
            location = settings.get("location", "").strip()
            if location:
                db.add_task_log(task_id, f"账号【{nickname}】: 正在设置地理位置：【{location}】...")
                input_el = page.locator('input[placeholder*="输入地理位置"]').first
                if not await input_el.count():
                    btn = page.locator('span:has-text("输入地理位置")').first
                    if await btn.count() > 0:
                        try:
                            await self._click_humanlike(page, btn)
                            await asyncio.sleep(1.5)
                            input_el = page.locator('input[placeholder*="输入地理位置"]').first
                        except Exception:
                            pass
                
                if await input_el.count() > 0 and await input_el.is_visible():
                    try:
                        await self._click_humanlike(page, input_el)
                        await page.keyboard.press("Control+A")
                        await page.keyboard.press("Backspace")
                        await input_el.type(location, delay=50)
                        await asyncio.sleep(2.5)
                        
                        option = page.locator('div[role="listbox"] div[role="option"]').first
                        if await option.count() > 0:
                            await self._click_humanlike(page, option)
                            await asyncio.sleep(1)
                            db.add_task_log(task_id, f"账号【{nickname}】: 地理位置已成功关联：【{location}】。")
                        else:
                            db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 未搜索到匹配的位置，跳过设置。")
                            await page.keyboard.press("Escape")
                    except Exception as loc_err:
                        db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 关联位置出错: {str(loc_err)}")
                        await page.keyboard.press("Escape")
                else:
                    db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 无法定位到输入地理位置框，跳过。")

            # 6. 同时发布（西瓜/头条）
            sync = settings.get("sync_publish", False)
            if not is_note and sync:
                db.add_task_log(task_id, f"账号【{nickname}】: 正在开启【同时发布到】开关...")
                sync_label = page.locator('text="同时发布到"').first
                if not await sync_label.count():
                    sync_label = page.locator('text="同时发布"').first
                
                sync_clicked = False
                if await sync_label.count() > 0 and await sync_label.is_visible():
                    try:
                        parent_div = sync_label.locator("xpath=..").locator(".semi-switch").first
                        if await parent_div.count() > 0:
                            checked_status = await parent_div.get_attribute("class") or ""
                            if "checked" not in checked_status:
                                await self._click_humanlike(page, parent_div)
                                await asyncio.sleep(1)
                                db.add_task_log(task_id, f"账号【{nickname}】: 已勾选同时发布！")
                            else:
                                db.add_task_log(task_id, f"账号【{nickname}】: 同时发布开关已是开启状态。")
                            sync_clicked = True
                    except Exception:
                        pass
                
                if not sync_clicked:
                    try:
                        third_part_element = '[class^="info"] > [class^="first-part"] div div.semi-switch'
                        if await page.locator(third_part_element).count():
                            checked_status = await page.eval_on_selector(third_part_element, "div => div.className")
                            if "semi-switch-checked" not in checked_status:
                                await page.locator(third_part_element).locator("input.semi-switch-native-control").click()
                                await asyncio.sleep(1)
                                db.add_task_log(task_id, f"账号【{nickname}】: 已成功勾选同步发布！")
                    except Exception:
                        pass

            # 7. 谁可以看 (公开 / 好友 / 仅自己可见)
            vis = settings.get("visibility", "public")
            vis_map = {"public": "公开", "friends": "好友", "private": "仅自己可见"}
            vis_text = vis_map.get(vis, "公开")
            if vis != "public":
                db.add_task_log(task_id, f"账号【{nickname}】: 正在设置可见性为：【{vis_text}】...")
                vis_btn = page.locator(f'[class*="radio"]:has-text("{vis_text}")').first
                if not await vis_btn.count():
                    vis_btn = page.locator(f'label:has-text("{vis_text}")').first
                
                if await vis_btn.count() > 0:
                    try:
                        await self._click_humanlike(page, vis_btn)
                        await asyncio.sleep(1)
                        db.add_task_log(task_id, f"账号【{nickname}】: 已切换可见范围为：【{vis_text}】。")
                    except Exception as vis_err:
                        db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 切换可见范围出错: {str(vis_err)}")

            # 8. 保存权限 (允许 / 不允许 下载)
            save_perm = settings.get("save_permission", "allow")
            save_text = "允许" if save_perm == "allow" else "不允许"
            if not is_note and save_perm != "allow":
                db.add_task_log(task_id, f"账号【{nickname}】: 正在设置作品保存下载权限为【{save_text}】...")
                save_section = page.locator('div:has-text("保存权限")').first
                save_btn = None
                if await save_section.count() > 0:
                    save_btn = save_section.locator(f'[class*="radio"]:has-text("{save_text}")').first
                    if not await save_btn.count():
                        save_btn = save_section.locator(f'label:has-text("{save_text}")').first
                
                if not save_btn or not await save_btn.count():
                    save_btn = page.locator(f'[class*="radio"]:has-text("{save_text}")').first
                
                if await save_btn.count() > 0:
                    try:
                        await self._click_humanlike(page, save_btn)
                        await asyncio.sleep(1)
                        db.add_task_log(task_id, f"账号【{nickname}】: 已设置保存下载权限：【{save_text}】。")
                    except Exception as save_err:
                        db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 设置保存权限出错: {str(save_err)}")

            # 9. 定时发布
            time_type = settings.get("publish_time_type", "immediate")
            scheduled_time = settings.get("scheduled_time")
            if time_type == "scheduled" and scheduled_time:
                db.add_task_log(task_id, f"账号【{nickname}】: 正在设置定时发布为：【{scheduled_time}】...")
                time_btn = page.locator("[class^='radio']:has-text('定时发布')").first
                if not await time_btn.count():
                    time_btn = page.locator("label:has-text('定时发布')").first
                
                if await time_btn.count() > 0:
                    try:
                        await self._click_humanlike(page, time_btn)
                        await asyncio.sleep(2)
                        
                        time_input = page.locator('.semi-input[placeholder="日期和时间"]').first
                        if not await time_input.count():
                            time_input = page.locator('input[placeholder*="日期"]').first
                            
                        if await time_input.count() > 0:
                            await self._click_humanlike(page, time_input)
                            await asyncio.sleep(0.5)
                            await page.keyboard.press("Control+A")
                            await page.keyboard.press("Backspace")
                            await asyncio.sleep(0.5)
                            
                            formatted_time = scheduled_time.replace("T", " ")[:16] # YYYY-MM-DD HH:MM
                            await page.keyboard.type(formatted_time)
                            await page.keyboard.press("Enter")
                            await asyncio.sleep(1.5)
                            db.add_task_log(task_id, f"账号【{nickname}】: 定时发布已设置成功！【{formatted_time}】。")
                        else:
                            db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 定时发布输入框未找到。")
                    except Exception as st_err:
                        db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 设定发布时间时出错: {str(st_err)}")
                else:
                    db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 未能找到“定时发布”单选开关。")

            db.add_task_log(task_id, f"账号【{nickname}】: 所有发布高级配置完成。正在触发发布...")
            await self._dismiss_modals(page, task_id)
            
            # Locate and click the "发布" (Publish) button
            publish_btn = None
            for selector in [
                'button:has-text("发布")',
                'button[class*="publish"]',
                'text=发布',
                'div[class*="publish"] button'
            ]:
                try:
                    loc = page.locator(selector).last
                    if await loc.is_visible() and await loc.is_enabled():
                        publish_btn = loc
                        logger.info(f"Located publish button using: {selector}")
                        break
                except Exception:
                    continue
                    
            if not publish_btn:
                # Safe fallback
                publish_btn = page.get_by_role("button", name="发布", exact=True).last
                
            await self._click_humanlike(page, publish_btn)
            db.add_task_log(task_id, f"账号【{nickname}】: 已点击发布按钮，正在检测安全验证状态...")
            
            # Detect and wait for any slide captcha that appears after clicking Publish
            await self._detect_and_wait_for_captcha(page, task_id, nickname)
            
            # Wait up to 5 seconds to check if a security verification pop-up appears
            is_verified = True
            verification_triggered = False
            
            for _ in range(10):
                await asyncio.sleep(0.5)
                has_verification = await page.locator('text=接收短信验证码').is_visible() or \
                                   await page.locator('text=安全验证').is_visible() or \
                                   await page.locator('text=使用原设备扫码').is_visible() or \
                                   await page.locator('text=当前手机号').is_visible()
                if has_verification:
                    verification_triggered = True
                    break
                    
            if verification_triggered:
                # Detect if it's SMS code input verification
                is_sms = False
                for sms_indicator in ['text=接收短信验证码', 'input[placeholder*="验证码"]', 'input[placeholder*="短信"]']:
                    try:
                        el = page.locator(sms_indicator).first
                        if await el.count() > 0 and await el.is_visible():
                            is_sms = True
                            break
                    except Exception:
                        pass
                
                # Expose verification state
                if is_sms:
                    db.add_task_log(task_id, f"⚠️ 账号【{nickname}】: 触发短信验证码校验！正在切换为验证码输入模式...")
                    
                    # Set step to verifying sms
                    if job_id:
                        db.update_publish_job_step(job_id, "verifying")
                        
                    # Auto click send button if visible
                    for send_sel in ['text=发送验证码', 'text=获取验证码', 'text=获取', 'button:has-text("发送")', 'button:has-text("获取")']:
                        try:
                            btn = page.locator(send_sel).first
                            if await btn.count() > 0 and await btn.is_visible() and await btn.is_enabled():
                                await self._click_humanlike(page, btn)
                                db.add_task_log(task_id, f"账号【{nickname}】: 已自动点击发送验证码。")
                                break
                        except Exception:
                            pass
                    
                    await asyncio.sleep(2)
                    
                    # Capture screenshot of the verification modal dialog
                    screenshot_bytes = None
                    for selector in ['div.dy-modal', 'div[class*="modal"]', 'div[class*="dialog"]', '.portal-container']:
                        try:
                            loc = page.locator(selector).last
                            if await loc.count() > 0 and await loc.is_visible() and ("短信" in await loc.inner_text() or "验证" in await loc.inner_text()):
                                screenshot_bytes = await loc.screenshot(timeout=5000)
                                break
                        except Exception:
                            continue
                            
                    if not screenshot_bytes:
                        screenshot_bytes = await page.screenshot(clip={"x": 420, "y": 170, "width": 440, "height": 460})
                        
                    base64_img = f"data:image/png;base64,{base64.b64encode(screenshot_bytes).decode('utf-8')}"
                    
                    if job_id:
                        db.update_publish_job_step(job_id, "verifying", "waiting_verification_sms", base64_img)
                        db.add_task_log(task_id, f"账号【{nickname}】: 🔑 验证码输入框获取成功！请前往控制台“发布日志监控”面板，点击该账号闪烁的【🔑 待验证】按钮输入验证码！")
                    else:
                        db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 验证码获取成功，但因参数缺失无法显示在前端大盘！")
                else:
                    db.add_task_log(task_id, f"⚠️ 账号【{nickname}】: 触发安全发布验证！正在切换为二维码验证模式...")
                    
                    # Set step to verifying
                    if job_id:
                        db.update_publish_job_step(job_id, "verifying")
                        
                    # Click "使用原设备扫码" to show the QR code
                    clicked_qr_mode = False
                    for selector in ['text=使用原设备扫码', 'div:has-text("使用原设备扫码")', 'span:has-text("使用原设备扫码")', 'a:has-text("使用原设备扫码")']:
                        try:
                            el = page.locator(selector).first
                            if await el.count() > 0 and await el.is_visible():
                                await self._click_humanlike(page, el)
                                clicked_qr_mode = True
                                logger.info(f"Clicked QR verification mode selector: {selector}")
                                break
                        except Exception:
                            continue
                            
                    if clicked_qr_mode:
                        await asyncio.sleep(2.5)
                        
                        # Capture screenshot of the QR verification modal dialog
                        screenshot_bytes = None
                        for selector in ['div.dy-modal', 'div[class*="modal"]', 'div[class*="dialog"]', '.portal-container']:
                            try:
                                loc = page.locator(selector).last
                                if await loc.count() > 0 and await loc.is_visible() and "扫码" in await loc.inner_text():
                                    screenshot_bytes = await loc.screenshot(timeout=5000)
                                    break
                            except Exception:
                                continue
                                
                        if not screenshot_bytes:
                            # Fallback: take viewport clip containing modal coordinates
                            screenshot_bytes = await page.screenshot(clip={"x": 420, "y": 170, "width": 440, "height": 460})
                            
                        base64_qr = f"data:image/png;base64,{base64.b64encode(screenshot_bytes).decode('utf-8')}"
                        
                        if job_id:
                            db.update_publish_job_step(job_id, "verifying", "waiting_verification", base64_qr)
                            db.add_task_log(task_id, f"账号【{nickname}】: 🔑 二维码获取成功！请前往控制台“发布日志监控”面板，点击该账号闪烁的【🔑 待验证】按钮扫码！")
                        else:
                            db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 二维码获取成功，但因内部参数缺失无法渲染至前端大盘！")
                    else:
                        db.add_task_log(task_id, f"账号【{nickname}】: ❌ 无法切换为二维码验证模式，发布终止。")
                        return False, "安全验证模式切换失败，无法显示二维码。"
                
                # Poll and wait up to 120s for scanning confirmation or SMS code entry
                is_verified = False
                for sec in range(60): # 120s total polling
                    await asyncio.sleep(2)
                    
                    # Check if a code was submitted via API
                    if job_id in self.verification_codes:
                        code = self.verification_codes.pop(job_id)
                        db.add_task_log(task_id, f"账号【{nickname}】: 收到用户提交的验证码：{code}，正在自动输入并验证...")
                        try:
                            # Find input field and type code
                            for input_sel in ['input[placeholder*="验证码"]', 'input[placeholder*="短信"]', 'input[type="text"]']:
                                field = page.locator(input_sel).first
                                if await field.count() > 0 and await field.is_visible():
                                    await field.fill("")
                                    await field.type(code, delay=100)
                                    break
                            
                            await asyncio.sleep(1)
                            
                            # Click confirm button
                            for confirm_sel in ['text=确定', 'text=提交', 'button:has-text("确定")', 'button:has-text("提交")']:
                                btn = page.locator(confirm_sel).first
                                if await btn.count() > 0 and await btn.is_visible():
                                    await self._click_humanlike(page, btn)
                                    break
                                    
                            db.add_task_log(task_id, f"账号【{nickname}】: 验证码已输入并提交，正在等待校验结果...")
                        except Exception as ve:
                            db.add_task_log(task_id, f"⚠️ 账号【{nickname}】: 自动填入验证码失败: {ve}")
                            
                    # Verify successful scan/submit (popup disappeared or creator center homepage redirected)
                    current_url = page.url
                    modal_active = await page.locator('text=接收短信验证码').is_visible() or \
                                   await page.locator('text=安全验证').is_visible() or \
                                   await page.locator('text=使用原设备扫码').is_visible() or \
                                   await page.locator('text=当前手机号').is_visible() or \
                                   await page.locator('input[placeholder*="验证码"]').is_visible()
                                   
                    if "manage" in current_url or not modal_active:
                        is_verified = True
                        break
                        
                if is_verified:
                    if job_id:
                        db.update_publish_job_step(job_id, "editing", "running")
                    db.add_task_log(task_id, f"账号【{nickname}】: 🎉 安全校验已通过！正在进行最终视频入库...")
                    await asyncio.sleep(6)
                else:
                    db.add_task_log(task_id, f"账号【{nickname}】: ❌ 安全验证超时，用户未能在 120 秒内进行扫码或短信校验，发布取消！")
                    return False, "安全验证超时，用户未能在 120 秒内完成校验。"
            else:
                db.add_task_log(task_id, f"账号【{nickname}】: 无需安全验证，视频进入直接入库排队...")
                await asyncio.sleep(8) # Wait for processing as usual
                
            # --- START VERIFICATION CHECK ---
            db.add_task_log(task_id, f"账号【{nickname}】: 正在导航至内容管理页核实发布结果...")
            try:
                # Go to content management page
                await page.goto("https://creator.douyin.com/creator-micro/content/manage", timeout=30000, wait_until="domcontentloaded")
                await asyncio.sleep(5)
                await self._dismiss_modals(page, task_id)
                
                verification_success = False
                verified_status = "未知"
                
                # Retry up to 3 times to allow platform list sync delays
                for retry in range(3):
                    if retry > 0:
                        db.add_task_log(task_id, f"账号【{nickname}】: 未能在内容列表首项核实到对应视频，第 {retry} 次刷新重试中...")
                        await page.reload(wait_until="domcontentloaded")
                        await asyncio.sleep(4)
                        await self._dismiss_modals(page, task_id)
                        
                    # Evaluate DOM search script to identify matched elements and parent status Term tags
                    result = await page.evaluate("""(publishedTitle) => {
                        const cleanTitle = publishedTitle.trim().substring(0, 15);
                        const allElements = Array.from(document.querySelectorAll('div, span, p, a'));
                        
                        for (const el of allElements) {
                            if (el.children.length === 0 && el.innerText && el.innerText.trim().includes(cleanTitle)) {
                                let parent = el.parentElement;
                                for (let depth = 0; depth < 6; depth++) {
                                    if (!parent) break;
                                    const text = parent.innerText;
                                    for (const status of ["已发布", "审核中", "发布失败", "草稿", "未通过"]) {
                                        if (text.includes(status) && !text.includes("作品列表") && !text.includes("内容管理")) {
                                            return { title: el.innerText.trim(), status: status };
                                        }
                                    }
                                    parent = parent.parentElement;
                                }
                                return { title: el.innerText.trim(), status: "已上传(未检测到状态)" };
                            }
                        }
                        return null;
                    }""", title)
                    
                    if result:
                        verification_success = True
                        verified_status = result["status"]
                        db.add_task_log(task_id, f"账号【{nickname}】: 最终发布结果核实成功！作品名: 【{result['title']}】，状态标签: 【{verified_status}】")
                        break
                        
                if not verification_success:
                    db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 警告：未能在内容管理列表首项成功检索到该视频，可能因为平台系统延迟，请稍后确认。")
            except Exception as ev:
                db.add_task_log(task_id, f"账号【{nickname}】: ⚠️ 验证查询过程中发生异常: {str(ev)}，跳过核实。")
            # --- END VERIFICATION CHECK ---

            # Capture updated active cookies (refreshes safety token, csrf and keep-alive headers)
            updated_cookies = await context.cookies()
            db.add_or_update_account(
                nickname=nickname,
                avatar=account.get("avatar", ""),
                sec_uid=account["sec_uid"],
                cookies=updated_cookies,
                proxy=proxy,
                status="active"
            )
            # Also persist storage_state file for next launch
            try:
                storage_state_dir = os.path.join(os.getcwd(), ".storage_states")
                storage_state_file = os.path.join(storage_state_dir, f"account_{account_id}.json")
                await context.storage_state(path=storage_state_file)
                logger.info(f"storage_state saved for account {account_id}")
            except Exception as ss_err:
                logger.warning(f"Failed to save storage_state: {ss_err}")
            
            if job_id:
                db.update_publish_job_step(job_id, "completed", "completed")
            db.add_task_log(task_id, f"账号【{nickname}】: ✅ 视频发布与核实流程全部结束，Cookies 已自动更新！")
            return True, ""
            
        except Exception as e:
            logger.error(f"Error publishing video for account {nickname}: {e}")
            
            # Check if the failure was actually due to cookie expiration
            is_expired = False
            try:
                if page and not page.is_closed():
                    current_url = page.url
                    if "login" in current_url or await page.locator("text=扫码登录").first.is_visible() or await page.locator("text=快捷登录").first.is_visible():
                        is_expired = True
            except Exception:
                pass
                
            if is_expired:
                db.add_task_log(task_id, f"账号【{nickname}】: ❌ 发布异常中检测到登录已失效！Cookies 已过期或被平台风控强制下线。")
                db.update_account_status(account_id, "expired")
                return False, "登录已失效，请重新扫码登录"
            else:
                db.add_task_log(task_id, f"账号【{nickname}】: ❌ 自动发布异常 (可能触发平台限制或网络错误): {str(e)}")
                return False, f"执行异常: {str(e)}"
        finally:
            try:
                if page:
                    await page.close()
            except Exception:
                pass
            try:
                if context:
                    await context.close()
            except Exception:
                pass
