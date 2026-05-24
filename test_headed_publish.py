import os
import sys
import asyncio
import logging
from playwright.async_api import async_playwright
from playwright_stealth import Stealth
import db
from browser import FINGERPRINT_NOISE_JS

# Setup logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("HeadedPublishTest")

async def main():
    print("=================================================================")
    print("🚀 抖音网页端有头模式发布调试助手")
    print("=================================================================")
    print("本脚本将以【可见的浏览器窗口 (headless=False)】启动发布流程。")
    print("这样您可以亲眼目睹视频上传、标题录入以及点击发布按钮的完整过程。")
    print("如果遇到任何弹窗阻挡（如实名认证、服务条款协议），您可以直接在浏览器中手动关掉。")
    print("=================================================================\n")

    # Load active account
    accounts = db.get_accounts()
    active_accounts = [acc for acc in accounts if acc["status"] == "active"]
    
    if not active_accounts:
        logger.error("❌ 数据库中没有处于 active 状态的账号！请先运行 app.py 扫码添加账号。")
        return
        
    # Select the first active account for debugging
    target_account = active_accounts[0]
    nickname = target_account["nickname"]
    logger.info(f"👉 选定调试账号: 【{nickname}】 (ID: {target_account['id']})")
    
    video_path = r"D:\daima\douyin-web\视频.mp4"
    if not os.path.exists(video_path):
        logger.error(f"❌ 测试视频文件不存在: {video_path}")
        return
        
    logger.info(f"👉 准备上传视频: {video_path}")
    title = "我的第一个抖音矩阵测试视频！#科技 #自动化发视频"
    
    # Reload cookies from db
    account_id = target_account["id"]
    # Re-retrieve cookies (which are JSON parsed in get_account)
    account_full = db.get_account(account_id)
    cookies = account_full["cookies"]
    proxy = account_full["proxy"]
    
    async with async_playwright() as p:
        logger.info("正在启动有头模式 Chrome 浏览器...")
        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-web-security"
        ]
        
        context_args = {
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "viewport": {"width": 1280, "height": 800},
            "locale": "zh-CN",
            "timezone_id": "Asia/Shanghai"
        }
        if proxy and proxy.get("server"):
            context_args["proxy"] = proxy
            logger.info(f"使用绑定代理 IP: {proxy.get('server')}")
            
        browser = await p.chromium.launch(headless=False, args=launch_args)
        context = await browser.new_context(**context_args)
        await context.add_init_script(FINGERPRINT_NOISE_JS)
        page = await context.new_page()
        
        # Apply stealth
        await Stealth().apply_stealth_async(page)
        
        # Inject cookies
        await context.add_cookies(cookies)
        logger.info("Cookies 注入完成。")
        
        # Navigate to creator portal upload page
        logger.info("正在导航至创作者中心上传页面...")
        await page.goto("https://creator.douyin.com/creator-micro/content/upload", timeout=45000, wait_until="domcontentloaded")
        await asyncio.sleep(4)
        
        # Check for expired session
        current_url = page.url
        if "login" in current_url or await page.locator("text=扫码登录").first.is_visible() or await page.locator("text=快捷登录").first.is_visible():
            logger.error("❌ 该账号的 Cookies 已失效，请在 app.py 的控制台重新登录扫码！")
            db.update_account_status(account_id, "expired")
            await browser.close()
            return
            
        logger.info("登录验证成功，正在定位文件上传输入框...")
        
        file_input = page.locator('input[type="file"]').first
        await file_input.wait_for(state="attached", timeout=15000)
        
        logger.info("正在模拟传输视频文件...")
        await file_input.set_input_files(video_path)
        logger.info("视频文件已选择，正在上传...")
        
        # Wait for upload completion
        upload_success = False
        for i in range(90):
            await asyncio.sleep(1)
            page_text = await page.content()
            if "上传成功" in page_text or "上传已完成" in page_text or "发布" in page_text and "简介" in page_text:
                upload_success = True
                break
                
        if not upload_success:
            logger.error("❌ 视频上传超时，未检测到成功响应！")
            await browser.close()
            return
            
        logger.info("✅ 视频上传成功！正在定位富文本编辑器...")
        await asyncio.sleep(2)
        
        # Locate description textbox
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
                    logger.info(f"定位到简介框，选择器: {selector}")
                    break
            except Exception:
                continue
                
        if not editor:
            logger.warning("⚠️ 未能准确定位到简介框，将尝试使用 Tab 键落焦输入...")
            await page.keyboard.press("Tab")
            await asyncio.sleep(1)
        else:
            await editor.click()
            await asyncio.sleep(0.5)
            await page.keyboard.press("Control+A")
            await page.keyboard.press("Backspace")
            await asyncio.sleep(0.5)
            await editor.type(title, delay=100)
            await asyncio.sleep(2)
            
        logger.info("正在寻找发布按钮并执行点击...")
        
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
                    logger.info(f"定位到发布按钮，选择器: {selector}")
                    break
            except Exception:
                continue
                
        if not publish_btn:
            publish_btn = page.get_by_role("button", name="发布", exact=True).last
            
        logger.info("👉 即将点击‘发布’按钮...")
        await publish_btn.click()
        logger.info("已点击发布按钮！")
        
        print("\n👉 ===================================================================")
        print("👉 【观察与诊断时刻】")
        print("👉 浏览器现在保持打开状态。请在弹出的浏览器窗口中观察页面变化：")
        print("👉 1. 是否弹出了‘创作者协议同意’、‘实名认证须知’或‘发文规范同意’弹窗？")
        print("👉 2. 视频是否已经成功入库并跳转到了‘内容管理’页面？")
        print("👉 请在浏览器中确认结果后，回到本控制台，按【回车键 (Enter)】继续并关闭浏览器...")
        print("👉 ===================================================================\n")
        
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, input)
        
        # Save updated cookies back to db
        updated_cookies = await context.cookies()
        db.add_or_update_account(
            nickname=nickname,
            avatar=target_account.get("avatar", ""),
            sec_uid=target_account["sec_uid"],
            cookies=updated_cookies,
            proxy=proxy,
            status="active"
        )
        logger.info("已提取本次交互的最新 Cookies 并写回 SQLite 数据库！")
        
        await browser.close()
        logger.info("测试结束，浏览器关闭。")

if __name__ == "__main__":
    if sys.platform.startswith('win'):
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    asyncio.run(main())
