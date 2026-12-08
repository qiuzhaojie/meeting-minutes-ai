"""录制系统功能演示视频。

用真实浏览器自动操作完整流程（登录 -> 数据隔离 -> 待办状态 -> 方案A跨版本 ->
方案B按版本复核 -> 反馈回写 -> 统计去重），全程录屏并在页面上叠加中文步骤字幕。

运行前请确保服务在 8020 端口运行：
    uvicorn main:app --host 127.0.0.1 --port 8020

录制完成后用 ffmpeg 转成 mp4（脚本会自动调用 imageio-ffmpeg 自带的 ffmpeg）：
    python backend/scripts/record_demo.py
"""
import os
import sys
import time
import shutil
import subprocess
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8020"
ROOT = Path(__file__).resolve().parents[2]          # meeting-minutes-ai
SCRIPT_DIR = Path(__file__).resolve().parent
TMP_VIDEO_DIR = ROOT / "backend" / "data" / "_demo_record"
OUTPUT_MP4 = ROOT / "demo_video.mp4"

# 每步字幕停留时间（秒）
STEP_PAUSE = 2.2
LONG_PAUSE = 3.2


def caption(page, text, title="会议纪要智能生成与待办提取系统"):
    """在页面底部叠加中文字幕浮层。"""
    page.evaluate(
        """({text, title}) => {
            let el = document.getElementById('__demo_caption');
            if (!el) {
                el = document.createElement('div');
                el.id = '__demo_caption';
                el.style.cssText = [
                    'position:fixed', 'left:0', 'right:0', 'bottom:0', 'z-index:999999',
                    'background:rgba(15,23,42,0.94)', 'color:#fff',
                    'padding:16px 28px 20px', 'font-family:Microsoft YaHei,SimHei,sans-serif',
                    'box-shadow:0 -4px 20px rgba(0,0,0,0.3)', 'border-top:3px solid #6366f1',
                ].join(';');
                el.innerHTML = '<div id="__demo_caption_title" style="font-size:15px;color:#a5b4fc;margin-bottom:6px;"></div>'
                            + '<div id="__demo_caption_text" style="font-size:22px;line-height:1.5;font-weight:600;"></div>';
                document.body.appendChild(el);
            }
            document.getElementById('__demo_caption_title').textContent = title;
            document.getElementById('__demo_caption_text').textContent = text;
        }""",
        {"text": text, "title": title},
    )


def pause(page, seconds=STEP_PAUSE):
    time.sleep(seconds)


def step(page, text, seconds=STEP_PAUSE):
    caption(page, text)
    pause(page, seconds)


def fill_login(page, username, password):
    """登录页：用户名、密码、提交。"""
    page.locator('input[autocomplete="username"]').fill(username)
    page.locator('input[type="password"]').fill(password)
    page.locator('button[type="submit"]').click()
    page.wait_for_selector('text=会议记录管理', timeout=15000)


def logout(page):
    page.get_by_role("button", name="退出登录").click()
    page.wait_for_selector('input[autocomplete="username"]', timeout=15000)


def open_minute_by_title(page, title):
    """在会议列表里按主题找到会议，点其“查看纪要”。"""
    row = page.locator("tr", has=page.locator("strong", has_text=title)).first
    row.wait_for(timeout=15000)
    row.get_by_role("button", name="查看纪要").click()
    page.wait_for_selector("text=纪要编号", timeout=15000)


def goto_tab(page, name):
    page.get_by_role("button", name=name, exact=True).click()
    page.wait_for_timeout(800)


def ffmpeg_path():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def convert_to_mp4(webm_path: Path, mp4_path: Path):
    ff = ffmpeg_path()
    if not ff:
        print("[warn] 未找到 ffmpeg，保留 webm 文件")
        return None
    cmd = [
        ff, "-y", "-loglevel", "error",
        "-i", str(webm_path),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(mp4_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print("[warn] 转码失败，保留 webm：", result.stderr[:400])
        return None
    return mp4_path


def main():
    # 连通性检查
    import urllib.request
    try:
        urllib.request.urlopen(BASE + "/api/health", timeout=5)
    except Exception as exc:
        print("[error] 无法连接服务，请先启动 8020 端口的 uvicorn：", exc)
        sys.exit(1)

    if TMP_VIDEO_DIR.exists():
        shutil.rmtree(TMP_VIDEO_DIR, ignore_errors=True)
    TMP_VIDEO_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        # 优先用系统已安装的 Chrome，避免下载 Playwright 自带 Chromium
        chrome_path = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
        if not Path(chrome_path).exists():
            chrome_path = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
        browser = p.chromium.launch(
            executable_path=chrome_path if Path(chrome_path).exists() else None,
            headless=True,
            args=["--disable-gpu", "--no-sandbox"],
        )
        context = browser.new_context(
            viewport={"width": 1440, "height": 900},
            device_scale_factor=1,
            record_video_dir=str(TMP_VIDEO_DIR),
            record_video_size={"width": 1440, "height": 900},
        )
        page = context.new_page()

        try:
            # ============ 开场 ============
            page.goto(BASE, wait_until="networkidle", timeout=30000)
            page.wait_for_selector('input[autocomplete="username"]', timeout=20000)
            step(page, "本演示将展示：账号权限隔离、待办状态与跨版本继承、按版本精确复核回写、统计去重。", LONG_PAUSE)

            # ============ 1. 参会人登录：数据隔离 ============
            step(page, "1. 参会人登录：使用张三账号（zhangsan / Zhang@123456）登录。", STEP_PAUSE)
            fill_login(page, "zhangsan", "Zhang@123456")
            step(page, "2. 权限隔离：张三只能看到本人录入的 2 场会议，看不到其他人的记录。", LONG_PAUSE)

            # ============ 2. 组织者登录：查看全部 ============
            logout(page)
            step(page, "3. 退出后重新登录：切换账号只能通过退出登录，系统不在本地保存凭证。", STEP_PAUSE)
            fill_login(page, "organizer", "Org@123456")
            step(page, "4. 组织者登录：可查看全部 12 场会议，并负责复核兜底，但不能代改他人内容。", LONG_PAUSE)

            # ============ 3. 方案A：待办状态 + 跨版本继承 ============
            step(page, "5. 方案A：打开“缓存方案技术分享”，该会议有两个纪要版本，用同一稳定编号追踪待办。", STEP_PAUSE)
            open_minute_by_title(page, "缓存方案技术分享")
            step(page, "6. 当前打开的是最新版纪要；待办带稳定编号 todo_190_...，跨版本自动继承进度。", LONG_PAUSE)

            # 滚动到待办区
            page.locator("h3", has_text="待办").first.scroll_into_view_if_needed()
            step(page, "7. 待办状态可切换：记录人本人可把待办改为进行中 / 已完成 / 已逾期。", STEP_PAUSE)

            selects = page.locator("select.todo-status-select")
            if selects.count() >= 1:
                # 第一条待办：故意做成 overdue -> in_progress 演示
                selects.nth(0).select_option("in_progress")
                step(page, "8. 把第一条待办从“已逾期”改为“进行中”，状态即时保存并同步到所有版本。", STEP_PAUSE)
            if selects.count() >= 2:
                selects.nth(1).select_option("done")
                step(page, "9. 第二条待办改为“已完成”。同一编号在旧版 中的状态也会同步更新。", STEP_PAUSE)

            # ============ 4. 历史版本对比 ============
            page.get_by_role("button", name="历史版本").click()
            page.wait_for_selector("text=历史版本与对比", timeout=10000)
            step(page, "10. 方案A效果：历史版本对比可查看新旧两版纪要差异，同编号待办进度保持一致。", LONG_PAUSE)
            page.keyboard.press("Escape")
            page.evaluate("""() => {
                const masks = document.querySelectorAll('.modal-mask, .modal, [class*=modal]');
                masks.forEach(m => { if (m.style) m.style.display = 'none'; });
            }""")
            page.wait_for_timeout(500)

            # ============ 5. 方案B：按复核版本精确回写 ============
            step(page, "11. 方案B：组织者对“缓存方案技术分享”最新版纪要填写复核意见并采纳。", STEP_PAUSE)
            review_box = page.locator("textarea[placeholder*='复核意见']")
            if review_box.count() == 0:
                page.locator("h3", has_text="人工复核").first.scroll_into_view_if_needed()
            review_box = page.locator("textarea[placeholder*='复核意见']")
            review_box.fill("待办负责人已确认，进度状态已核对，同意采纳本版纪要。")
            step(page, "12. 复核意见单独落库，不覆盖 AI 生成结论；并精确绑定到当前纪要。", STEP_PAUSE)
            page.get_by_role("button", name="采纳", exact=True).click()
            page.wait_for_timeout(1200)
            # 复核采纳后纪要自动归档；滚动到底部展示复核结果区域
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(600)
            step(page, "13. 采纳后纪要自动归档；复核结果按版本精确回写，不会串到旧版。", LONG_PAUSE)

            # ============ 6. 组织者复核兜底：张三的纪要 ============
            goto_tab(page, "会议记录管理")
            page.evaluate("window.scrollTo(0, 0)")
            step(page, "14. 组织者兜底复核：打开张三提交的“客户端崩溃问题复盘”，能看到复核反馈。", STEP_PAUSE)
            open_minute_by_title(page, "客户端崩溃问题复盘")
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(600)
            step(page, "15. 这条由组织者代复核后退回（不采纳），反馈按版本回写到记录人张三可见的位置。", LONG_PAUSE)

            # ============ 7. 统计去重 ============
            goto_tab(page, "统计看板")
            step(page, "16. 统计看板：待办按会议只取最新版计数，17 个待办实例去重为 15 项。", LONG_PAUSE)

            # ============ 8. 结尾 ============
            goto_tab(page, "会议记录管理")
            step(page, "演示结束：完整链路为 录入 → 脱敏/知识检索 → AI生成 → 人工复核 → 待办跟踪 → 导出。", 4.0)

        finally:
            # 关闭页面与上下文，视频文件在此刻落盘
            page.close()
            context.close()
            browser.close()

    # 找到录制的 webm
    webm_files = list(TMP_VIDEO_DIR.rglob("*.webm"))
    if not webm_files:
        print("[error] 未找到录制的视频文件")
        sys.exit(1)
    webm = max(webm_files, key=lambda f: f.stat().st_mtime)
    print("[ok] 录制完成：", webm, webm.stat().st_size, "bytes")

    mp4 = convert_to_mp4(webm, OUTPUT_MP4)
    if mp4 and mp4.exists():
        print("[ok] MP4 已生成：", mp4, mp4.stat().st_size, "bytes")
        # 尝试复制到用户桌面，方便取用
        desktop = Path.home() / "Desktop"
        if desktop.exists():
            try:
                shutil.copy2(mp4, desktop / "会议纪要系统演示.mp4")
                print("[ok] 已复制到桌面：", desktop / "会议纪要系统演示.mp4")
            except Exception as exc:
                print("[warn] 复制到桌面失败：", exc)
    else:
        # 没有 ffmpeg 时把 webm 直接放到桌面
        desktop = Path.home() / "Desktop"
        if desktop.exists():
            try:
                shutil.copy2(webm, desktop / "会议纪要系统演示.webm")
                print("[ok] 已复制 webm 到桌面：", desktop / "会议纪要系统演示.webm")
            except Exception as exc:
                print("[warn] 复制失败：", exc)


if __name__ == "__main__":
    main()
