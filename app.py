import os
import sys
import uuid
import asyncio
import logging
from contextlib import asynccontextmanager
from typing import List, Optional

# Force ProactorEventLoop on Windows to support Playwright subprocesses properly
if sys.platform.startswith('win'):
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

# Automatically load and normalize Windows registry proxies into environment variables.
# This prevents "EOF occurred in violation of protocol" SSL errors on Windows by ensuring
# local/loopback proxies use 'http://' instead of 'https://' scheme.
try:
    import urllib.request
    proxies = urllib.request.getproxies()
    for scheme in ['http', 'https']:
        val = proxies.get(scheme)
        if val:
            if val.startswith('https://'):
                host = val.replace('https://', '', 1).split(':')[0]
                if host in ['127.0.0.1', 'localhost'] or host.startswith('192.168.') or host.startswith('10.'):
                    val = val.replace('https://', 'http://', 1)
            
            env_key = f"{scheme.upper()}_PROXY"
            if env_key not in os.environ and env_key.lower() not in os.environ:
                os.environ[env_key] = val
                print(f"INFO: Loaded system proxy: {env_key}={val}")
except Exception as proxy_err:
    print(f"Error loading system proxies: {proxy_err}")

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

import db
from browser import DouyinBrowserManager, STEALTH_JS_PATH
from duckduckgo_search import DDGS

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("DouyinWebPublisher")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
UPLOADS_DIR = os.path.join(BASE_DIR, "uploads")
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(1024 * 1024 * 1024)))
ALLOWED_VIDEO_EXTENSIONS = {".mp4"}
ALLOWED_VIDEO_CONTENT_TYPES = {"video/mp4", "application/octet-stream"}
DEFAULT_ALLOWED_ORIGINS = "http://127.0.0.1:8000,http://localhost:8000"
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("ALLOWED_ORIGINS", DEFAULT_ALLOWED_ORIGINS).split(",")
    if origin.strip()
]

os.makedirs(TEMPLATES_DIR, exist_ok=True)
os.makedirs(UPLOADS_DIR, exist_ok=True)

# Initialize browser manager
browser_manager = DouyinBrowserManager()

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    logger.info("Starting Douyin Web Publisher service...")
    yield
    # Shutdown: ensure we clean up all browser contexts to avoid memory leaks
    logger.info("Shutting down service, cleaning up browser sessions...")
    await browser_manager.cleanup_all_sessions()

app = FastAPI(
    title="抖音 Web 账号池与发布系统",
    description="基于 Playwright + FastAPI 的多账号矩阵视频分发控制台",
    version="1.0.0",
    lifespan=lifespan
)

# Enable CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

templates = Jinja2Templates(directory=TEMPLATES_DIR)

# --- PYDANTIC SCHEMAS ---

class ProxyConfig(BaseModel):
    server: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None

class QRRequest(BaseModel):
    proxy: Optional[ProxyConfig] = None

class AIOptimizeRequest(BaseModel):
    text: str

# --- BACKGROUND PUBLISH WORKER ---

async def run_publish_queue(task_id: int, video_path: str, title: str, account_ids: List[int]):
    """
    Executes the video publishing task (either sequentially or in parallel) in the background.
    """
    import json
    db.update_publish_task_status(task_id, "running")
    
    # Track completion status
    success_count = 0
    fail_count = 0
    
    # Query jobs
    task_data = db.get_publish_task(task_id)
    jobs_map = {job["account_id"]: job["id"] for job in task_data["jobs"]}
    
    # Parse settings from database
    settings_dict = {}
    if task_data and task_data.get("settings"):
        try:
            settings_dict = json.loads(task_data["settings"])
        except Exception as e:
            logger.error(f"Failed to parse settings JSON: {e}")

    publish_mode = settings_dict.get("publish_mode", "sequential")
    publish_concurrency = settings_dict.get("publish_concurrency", 3)
    
    db.add_task_log(task_id, f"🔔 批量分发控制系统已启动！当前模式: {'【并行发布】' if publish_mode == 'parallel' else '【串行排队】'}")

    if publish_mode == "parallel":
        db.add_task_log(task_id, f"⚡ 启动并行分发模式，最大并发数限额: {publish_concurrency} 个浏览器。")
        sem = asyncio.Semaphore(publish_concurrency)
        
        async def publish_worker(account_id, job_id, worker_index):
            nonlocal success_count, fail_count
            
            account = db.get_account(account_id)
            if not account:
                db.update_publish_job_step(job_id, "init", "failed", "账号已被从系统删除")
                db.add_task_log(task_id, f"❌ 账号 ID {account_id} 在数据库中未找到，跳过发布。")
                fail_count += 1
                return
                
            nickname = account["nickname"]
            
            # Stagger starting browsers slightly to prevent massive CPU/memory spikes and sqlite contention
            stagger_delay = worker_index * 6
            if stagger_delay > 0:
                db.add_task_log(task_id, f"⏳ 【账号: {nickname}】等待 {stagger_delay} 秒错峰启动浏览器...")
                await asyncio.sleep(stagger_delay)
                
            async with sem:
                if account.get("status") != "active":
                    db.update_publish_job_step(job_id, "init", "failed", "登录 Cookies 已过期或失效")
                    db.add_task_log(task_id, f"❌ 账号【{nickname}】: 检测到数据库中 Cookies 已标记为失效，自动跳过发布！")
                    fail_count += 1
                    return
                    
                db.update_publish_job_step(job_id, "init", "running")
                db.add_task_log(task_id, f"🎬 【账号: {nickname}】正在启动隔离浏览器...")
                
                success, error_msg = await browser_manager.publish_video(
                    account_id=account_id,
                    video_path=video_path,
                    title=title,
                    task_id=task_id,
                    settings=settings_dict
                )
                
                if success:
                    db.update_publish_job_step(job_id, "completed", "completed")
                    success_count += 1
                else:
                    db.update_publish_job(job_id, "failed", error_msg)
                    fail_count += 1

        tasks = []
        for i, account_id in enumerate(account_ids):
            job_id = jobs_map.get(account_id)
            if not job_id:
                continue
            tasks.append(asyncio.create_task(publish_worker(account_id, job_id, i)))
            
        await asyncio.gather(*tasks)

    else:
        # Sequential mode (original logic)
        for account_id in account_ids:
            job_id = jobs_map.get(account_id)
            if not job_id:
                continue
                
            account = db.get_account(account_id)
            if not account:
                db.update_publish_job_step(job_id, "init", "failed", "账号已被从系统删除")
                db.add_task_log(task_id, f"❌ 账号 ID {account_id} 在数据库中未找到，跳过发布。")
                fail_count += 1
                continue
                
            nickname = account["nickname"]
            
            if account.get("status") != "active":
                db.update_publish_job_step(job_id, "init", "failed", "登录 Cookies 已过期或失效")
                db.add_task_log(task_id, f"❌ 账号【{nickname}】: 检测到数据库中 Cookies 已标记为失效，自动跳过发布！")
                fail_count += 1
                continue
                
            db.update_publish_job_step(job_id, "init", "running")
            db.add_task_log(task_id, f"🎬 【账号: {nickname}】发布任务已挂起，正在启动隔离浏览器...")
            
            # Trigger Playwright publish execution
            success, error_msg = await browser_manager.publish_video(
                account_id=account_id,
                video_path=video_path,
                title=title,
                task_id=task_id,
                settings=settings_dict
            )
            
            if success:
                db.update_publish_job_step(job_id, "completed", "completed")
                success_count += 1
            else:
                db.update_publish_job(job_id, "failed", error_msg)
                fail_count += 1
                
            # Dynamic gap delay between posts to prevent anti-bot alarms (Gaussian random distribution)
            if account_id != account_ids[-1]:
                import random
                delay = int(random.gauss(120, 20))
                delay = max(45, delay)  # Ensure a safe hard floor of 45 seconds
                db.add_task_log(task_id, f"⏳ 正在模拟人工账号切换与准备工作，等待 {delay} 秒后自动启动下一账号分发...")
                await asyncio.sleep(delay)
            
    # Clean up local video file or images and cover image file
    try:
        if settings_dict.get("publish_type") == "note":
            image_paths = [p.strip() for p in video_path.split(",") if p.strip()]
            for img_p in image_paths:
                if os.path.exists(img_p):
                    os.remove(img_p)
            db.add_task_log(task_id, "🧹 本地图文暂存图片已成功清除。")
        else:
            if os.path.exists(video_path):
                os.remove(video_path)
                db.add_task_log(task_id, "🧹 本地视频暂存文件已成功清除。")
    except Exception as e:
        logger.error(f"Error removing temporary files: {e}")
        
    try:
        cover_path = settings_dict.get("cover_image_path")
        if cover_path and os.path.exists(cover_path):
            os.remove(cover_path)
            db.add_task_log(task_id, "🧹 本地自定义封面图片已成功清除。")
    except Exception as e:
        logger.error(f"Error removing temporary cover file: {e}")
        
    # Finalize task status
    final_status = "completed"
    if success_count == 0 and fail_count > 0:
        final_status = "failed"
        
    db.update_publish_task_status(task_id, final_status)
    db.add_task_log(
        task_id, 
        f"🎉 矩阵分发任务全部执行完毕！成功数: {success_count}，失败数: {fail_count}。"
    )

# --- API ENDPOINTS ---

@app.get("/", response_class=HTMLResponse)
async def read_index(request: Request):
    """Renders the gorgeous glassmorphism administration console dashboard."""
    return templates.TemplateResponse(request=request, name="index.html")

@app.get("/api/accounts")
async def get_accounts():
    """Fetches all accounts in the account pool."""
    accounts = db.get_accounts()
    # Strip sensitive cookies data for transmission
    for acc in accounts:
        acc.pop("cookies", None)
    return accounts

@app.delete("/api/accounts/{account_id}")
async def delete_account(account_id: int):
    """Deletes an account from the pool."""
    db.delete_account(account_id)
    return {"success": True, "message": "账号已成功从池中移除"}

@app.post("/api/accounts/check-status/{account_id}")
async def check_account_status(account_id: int):
    """
    Checks if the cookies for a specific account are still valid by navigating
    to the creator portal upload page in headed mode.
    """
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="账号不存在")
        
    cookies = account["cookies"]
    proxy = account["proxy"]
    
    await browser_manager.ensure_playwright()
    
    launch_args = [
        "--no-sandbox",
        "--disable-setuid-sandbox"
    ]
    
    context_args = {
        "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "viewport": {"width": 1280, "height": 800},
        "locale": "zh-CN",
        "timezone_id": "Asia/Shanghai",
        "permissions": ["geolocation"]
    }
    if proxy and proxy.get("server"):
        context_args["proxy"] = proxy
        
    context = None
    page = None
    
    try:
        profile_dir = os.path.join(os.getcwd(), ".profiles", f"profile_{account_id}")
        os.makedirs(profile_dir, exist_ok=True)
        
        # Minimal launch args to avoid detection fingerprints
        launch_args = [
            "--no-sandbox",
            "--disable-setuid-sandbox"
        ]
        
        # Launch persistent context with retry on lock
        context = None
        for attempt in range(1, 4):
            try:
                context = await browser_manager.playwright.chromium.launch_persistent_context(
                    user_data_dir=profile_dir,
                    headless=True,
                    channel="chrome",
                    args=launch_args,
                    ignore_default_args=["--enable-automation"],
                    **context_args
                )
                break
            except Exception as le:
                if "lock" in str(le).lower() or "use" in str(le).lower() or "close" in str(le).lower():
                    logger.warning(f"Profile directory for account ID {account_id} is locked, retrying launch (attempt {attempt})...")
                    await asyncio.sleep(2)
                else:
                    raise le
                    
        if not context:
            raise Exception("个人数据目录已被锁定，请确保没有其他发布或健康检测任务正在运行。")
            
        await context.add_init_script(path=str(STEALTH_JS_PATH))
        page = context.pages[0] if context.pages else await context.new_page()
        
        await context.add_cookies(cookies)
        
        # Navigate to creator portal to test session validity with retry
        nav_success = False
        for attempt in range(1, 3):
            try:
                await page.goto("https://creator.douyin.com/creator-micro/content/upload", timeout=15000, wait_until="domcontentloaded")
                nav_success = True
                break
            except Exception as ne:
                logger.warning(f"Health check navigation attempt {attempt} failed for account {account['nickname']}: {ne}")
                if attempt < 2:
                    await asyncio.sleep(2)
                    
        if not nav_success:
            raise Exception("导航至创作者中心测试页面超时，可能存在网络故障或被平台风控阻断")
            
        await asyncio.sleep(2)
        
        current_url = page.url
        is_login = "login" in current_url or await page.locator("text=扫码登录").first.is_visible() or await page.locator("text=快捷登录").first.is_visible()
        
        if is_login:
            db.update_account_status(account_id, "expired")
            return {"status": "expired", "message": "Cookies已过期或失效"}
        else:
            db.update_account_status(account_id, "active")
            return {"status": "active", "message": "正常活跃中"}
            
    except Exception as e:
        logger.error(f"Error checking cookies status for account {account['nickname']}: {e}")
        # Even if navigation fails/times out, check if the URL is redirected to login or login selectors are visible
        is_expired = False
        try:
            if page and not page.is_closed():
                current_url = page.url
                if "login" in current_url or await page.locator("text=扫码登录").first.is_visible() or await page.locator("text=快捷登录").first.is_visible():
                    is_expired = True
        except Exception:
            pass
            
        if is_expired:
            db.update_account_status(account_id, "expired")
            return {"status": "expired", "message": "检测发生异常但判定登录Cookies已失效"}
            
        return {"status": "unknown", "message": f"检测发生异常: {str(e)}"}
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

@app.post("/api/accounts/check-status-all")
async def check_all_accounts_status():
    """
    Checks the status of all registered accounts concurrently with a concurrency limit
    to prevent overwhelming system resources.
    """
    accounts = db.get_accounts()
    if not accounts:
        return {"success": True, "results": [], "message": "账号池为空"}
        
    # We use a semaphore to limit concurrent Playwright launches (max 3 at a time)
    sem = asyncio.Semaphore(3)
    
    async def check_single(acc):
        async with sem:
            try:
                res = await check_account_status(acc["id"])
                return {"id": acc["id"], "nickname": acc["nickname"], **res}
            except Exception as e:
                return {
                    "id": acc["id"], 
                    "nickname": acc["nickname"], 
                    "status": "unknown", 
                    "message": f"并发检测异常: {str(e)}"
                }
                
    tasks = [check_single(acc) for acc in accounts]
    results = await asyncio.gather(*tasks)
    
    return {"success": True, "results": results}

@app.post("/api/accounts/update-proxy/{account_id}")
async def update_proxy(account_id: int, proxy: ProxyConfig):
    """Updates the proxy configuration for an existing account."""
    proxy_dict = None
    if proxy.server:
        proxy_dict = {
            "server": proxy.server,
            "username": proxy.username or None,
            "password": proxy.password or None
        }
    db.update_account_proxy(account_id, proxy_dict)
    return {"success": True, "message": "代理配置已更新"}

@app.post("/api/accounts/login-qr")
async def get_login_qr(request: QRRequest):
    """
    Initializes a new headless login session and returns a QR code screenshot.
    """
    session_id = uuid.uuid4().hex
    proxy_dict = None
    if request.proxy and request.proxy.server:
        proxy_dict = {
            "server": request.proxy.server,
            "username": request.proxy.username or None,
            "password": request.proxy.password or None
        }
        
    try:
        # Generate QR code base64 from browser
        qr_code_base64 = await browser_manager.get_login_qrcode(session_id, proxy_dict)
        return {
            "success": True,
            "session_id": session_id,
            "qr_code": qr_code_base64
        }
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"无法生成登录二维码: {str(e)}"
        )

@app.get("/api/accounts/login-status/{session_id}")
async def get_login_status(session_id: str):
    """
    Polls the scan status of a specific login session.
    """
    status = await browser_manager.check_login_status(session_id)
    return JSONResponse(content=status)

class AIConfigSaveRequest(BaseModel):
    ai_optimize_provider: str
    ai_optimize_key: Optional[str] = ""
    ai_optimize_base_url: Optional[str] = ""
    ai_optimize_model: Optional[str] = ""
    ai_vision_provider: str
    ai_vision_key: Optional[str] = ""
    ai_vision_base_url: Optional[str] = ""
    ai_vision_model: Optional[str] = ""

@app.get("/api/config")
async def get_config():
    """Fetches system-level AI configuration."""
    return {
        "ai_optimize_provider": db.get_system_config("ai_optimize_provider", "duckduckgo"),
        "ai_optimize_key": db.get_system_config("ai_optimize_key", ""),
        "ai_optimize_base_url": db.get_system_config("ai_optimize_base_url", ""),
        "ai_optimize_model": db.get_system_config("ai_optimize_model", ""),
        "ai_vision_provider": db.get_system_config("ai_vision_provider", "local_mock"),
        "ai_vision_key": db.get_system_config("ai_vision_key", ""),
        "ai_vision_base_url": db.get_system_config("ai_vision_base_url", ""),
        "ai_vision_model": db.get_system_config("ai_vision_model", "")
    }

@app.post("/api/config")
async def save_config(config: AIConfigSaveRequest):
    """Saves system-level AI configuration."""
    db.set_system_config("ai_optimize_provider", config.ai_optimize_provider)
    db.set_system_config("ai_optimize_key", config.ai_optimize_key or "")
    db.set_system_config("ai_optimize_base_url", config.ai_optimize_base_url or "")
    db.set_system_config("ai_optimize_model", config.ai_optimize_model or "")
    db.set_system_config("ai_vision_provider", config.ai_vision_provider)
    db.set_system_config("ai_vision_key", config.ai_vision_key or "")
    db.set_system_config("ai_vision_base_url", config.ai_vision_base_url or "")
    db.set_system_config("ai_vision_model", config.ai_vision_model or "")
    return {"success": True, "message": "AI配置已成功保存！"}

@app.post("/api/ai_analyze_video")
async def ai_analyze_video(video: UploadFile = File(...)):
    """
    Accepts video file, extracts keyframes, runs multimodal vision analysis,
    and returns autofill data (title, description, tags).
    """
    original_filename = os.path.basename(video.filename or "upload.mp4")
    file_ext = os.path.splitext(original_filename)[1].lower() or ".mp4"
    if file_ext not in ALLOWED_VIDEO_EXTENSIONS:
        raise HTTPException(status_code=400, detail="仅支持 MP4 视频文件")
        
    temp_filename = f"temp_analyze_{uuid.uuid4().hex}{file_ext}"
    temp_path = os.path.join(UPLOADS_DIR, temp_filename)
    
    try:
        # Save temp video file
        with open(temp_path, "wb") as buffer:
            while True:
                chunk = await video.read(1024 * 1024)
                if not chunk:
                    break
                buffer.write(chunk)
    except Exception as e:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        raise HTTPException(status_code=500, detail=f"保存临时视频失败: {str(e)}")
    finally:
        await video.close()
        
    try:
        import ai_helper
        analysis_result = await ai_helper.run_video_analysis(temp_path)
        return {"success": True, **analysis_result}
    except Exception as e:
        logger.error(f"AI video analysis failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass

@app.post("/api/ai_optimize_text")
async def ai_optimize_text(request: AIOptimizeRequest):
    """
    Uses the configured copywriting AI engine to optimize the video description.
    """
    if not request.text or not request.text.strip():
        raise HTTPException(status_code=400, detail="原始文案不能为空")
        
    try:
        import ai_helper
        result = await ai_helper.run_text_optimize(request.text)
        return {"success": True, "optimized_text": result}
    except Exception as e:
        logger.error(f"AI Optimization Error: {e}")
        raise HTTPException(status_code=500, detail=f"AI 优化请求失败: {str(e)}")

@app.post("/api/publish")
async def publish_video_bulk(
    video: Optional[UploadFile] = File(None),
    images: Optional[List[UploadFile]] = File(None),
    title: str = Form(...),
    accounts: str = Form(...),  # Comma-separated account IDs, e.g., "1,2,3"
    cover_image: Optional[UploadFile] = File(None),
    settings: str = Form("{}")
):
    """
    Accepts video or image uploads, saves them, creates publish tasks, and triggers the background publish queue.
    """
    import json
    try:
        account_ids = [int(aid.strip()) for aid in accounts.split(",") if aid.strip()]
    except ValueError:
        raise HTTPException(status_code=400, detail="非法的账号 ID 格式列表")
        
    if not account_ids:
        raise HTTPException(status_code=400, detail="至少需要选择一个账号发布")
        
    title = title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="标题/简介不能为空")
        
    # Parse settings JSON
    try:
        settings_dict = json.loads(settings)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"高级配置 JSON 格式错误: {str(e)}")
        
    publish_type = settings_dict.get("publish_type", "video")
    temp_path = ""
    original_filename = ""
    
    if publish_type == "note":
        if not images:
            raise HTTPException(status_code=400, detail="图文发布模式下，必须上传至少一张图片")
            
        saved_image_paths = []
        try:
            for idx, img in enumerate(images):
                img_ext = os.path.splitext(os.path.basename(img.filename or f"img_{idx}.jpg"))[1].lower() or ".jpg"
                if img_ext not in [".jpg", ".jpeg", ".png", ".webp", ".bmp"]:
                    raise HTTPException(status_code=400, detail=f"不支持的图片格式: {img_ext}")
                    
                img_filename = f"note_{uuid.uuid4().hex}_{idx}{img_ext}"
                img_path = os.path.join(UPLOADS_DIR, img_filename)
                
                with open(img_path, "wb") as buffer:
                    while True:
                        chunk = await img.read(1024 * 1024)
                        if not chunk:
                            break
                        buffer.write(chunk)
                saved_image_paths.append(img_path)
                await img.close()
                
            original_filename = f"图文: {os.path.basename(images[0].filename or 'images')}"
            temp_path = ",".join(saved_image_paths)
            
        except Exception as e:
            for path in saved_image_paths:
                if os.path.exists(path):
                    os.remove(path)
            raise HTTPException(status_code=500, detail=f"保存上传图片失败: {str(e)}")
            
    else:
        # Video mode
        if not video:
            raise HTTPException(status_code=400, detail="视频发布模式下，必须上传视频文件")
            
        original_filename = os.path.basename(video.filename or "upload.mp4")
        file_ext = os.path.splitext(original_filename)[1].lower() or ".mp4"
        if file_ext not in ALLOWED_VIDEO_EXTENSIONS:
            raise HTTPException(status_code=400, detail="仅支持 MP4 视频文件")
        if video.content_type and video.content_type not in ALLOWED_VIDEO_CONTENT_TYPES:
            raise HTTPException(status_code=400, detail="上传文件类型必须为 MP4 视频")

        temp_filename = f"{uuid.uuid4().hex}{file_ext}"
        temp_path = os.path.join(UPLOADS_DIR, temp_filename)
        
        try:
            uploaded_bytes = 0
            with open(temp_path, "wb") as buffer:
                while True:
                    chunk = await video.read(1024 * 1024)
                    if not chunk:
                        break
                    uploaded_bytes += len(chunk)
                    if uploaded_bytes > MAX_UPLOAD_BYTES:
                        raise HTTPException(status_code=413, detail="视频文件超出最大上传限制")
                    buffer.write(chunk)
        except HTTPException:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            raise
        except Exception as e:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            raise HTTPException(status_code=500, detail=f"保存上传视频失败: {str(e)}")
        finally:
            await video.close()
        
    # Save cover image if uploaded
    if cover_image:
        cover_ext = os.path.splitext(os.path.basename(cover_image.filename or "cover.jpg"))[1].lower() or ".jpg"
        cover_filename = f"cover_{uuid.uuid4().hex}{cover_ext}"
        cover_path = os.path.join(UPLOADS_DIR, cover_filename)
        try:
            with open(cover_path, "wb") as buffer:
                while True:
                    chunk = await cover_image.read(1024 * 1024)
                    if not chunk:
                        break
                    buffer.write(chunk)
            settings_dict["cover_image_path"] = cover_path
        except Exception as e:
            if os.path.exists(cover_path):
                os.remove(cover_path)
            # Clean up uploaded video too
            if os.path.exists(temp_path):
                os.remove(temp_path)
            raise HTTPException(status_code=500, detail=f"保存封面图片失败: {str(e)}")
        finally:
            await cover_image.close()
        
    # Create SQLite entries
    task_id = db.create_publish_task(original_filename, title, len(account_ids), settings=json.dumps(settings_dict, ensure_ascii=False))
    for aid in account_ids:
        acc = db.get_account(aid)
        acc_name = acc["nickname"] if acc else f"未知账户(ID:{aid})"
        db.create_publish_job(task_id, aid, acc_name)
        
    # Launch background async loop
    asyncio.create_task(run_publish_queue(task_id, temp_path, title, account_ids))
    
    return {
        "success": True,
        "task_id": task_id,
        "message": "批量分发任务已成功挂载到后台队列"
    }

@app.get("/api/tasks")
async def get_tasks():
    """Fetches all tasks and their active progress."""
    return db.get_publish_tasks()

@app.get("/api/tasks/{task_id}")
async def get_task_details(task_id: int):
    """Fetches a specific publish task."""
    task = db.get_publish_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="发布任务未找到")
    return task

@app.post("/api/tasks/submit-verification-code")
async def submit_verification_code(payload: dict):
    """Submits a verification code for a specific publish job."""
    job_id = payload.get("job_id")
    code = payload.get("code")
    if not job_id or not code:
        raise HTTPException(status_code=400, detail="参数错误：job_id 或 code 缺失")
    
    # Store verification code on browser manager
    browser_manager.verification_codes[int(job_id)] = str(code).strip()
    return {"success": True, "message": "验证码已成功提交给后台浏览器"}


if __name__ == "__main__":
    import uvicorn
    # Disable reload on Windows for stability under ProactorEventLoop and Playwright processes
    uvicorn.run(app, host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8000")))
