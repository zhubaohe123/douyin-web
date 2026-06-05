# 抖音 Web 多账号矩阵视频发布系统（Douyin Web Publisher）

一个基于 **FastAPI + Playwright** 的抖音 Web 自动化发布系统，支持多账号管理、二维码登录、AI 文案优化和批量视频分发，适合内容运营团队进行多账号矩阵发布。

> 仅供学习与研究自动化与工程化能力。请在遵守抖音平台规则与当地法律法规前提下使用，禁止任何违规或侵权行为。

---

## 功能亮点

- 多账号管理：集中管理多个抖音账号的登录态与状态
- 二维码登录：通过扫码方式登录，支持代理配置
- 视频批量发布：支持一次上传视频并分发到多个账号
- AI 辅助文案：自动优化标题与描述，提高发布效率
- 队列任务执行：后台队列串行/并行执行，支持任务状态追踪
- 风控适配：使用 stealth 方案降低自动化特征

---

## 技术栈

- Python 3.10+
- FastAPI + Uvicorn
- Playwright / Patchright（playwright-stealth）
- SQLite（本地轻量存储）
- Jinja2 模板渲染

---

## 目录结构

```
.
├─ app.py                   # FastAPI 服务主入口与 API 路由
├─ browser.py               # 浏览器自动化核心（登录、发布、页面交互）
├─ ai_helper.py             # AI 文案优化辅助模块
├─ db.py                    # SQLite 数据库读写
├─ templates/               # 前端页面模板（index.html）
├─ uploads/                 # 上传的视频文件目录
├─ .profiles/               # 浏览器 profile 数据（登录态缓存）
├─ .storage_states/         # Playwright storage state（Cookie 等）
├─ requirements.txt         # Python 依赖
└─ LICENSE                  # MIT 开源协议
```

---

## 快速开始（Windows 为例）

1) 克隆项目
```bash
git clone https://github.com/zhubaohe123/douyin-web.git
cd douyin-web
```

2) 创建并激活虚拟环境（推荐）
```bash
python -m venv venv310
venv310\Scripts\activate
```

3) 安装依赖
```bash
pip install -r requirements.txt
```

4) 启动服务
```bash
python app.py
```
启动后访问：`http://127.0.0.1:8000`

---

## 使用说明（简要）

1. 在页面中创建/选择账号并扫码登录
2. 上传视频并填写标题、描述等信息
3. 选择目标账号（可多选）
4. 提交发布任务，查看任务进度与结果

---

## 配置与环境变量

可在环境变量中按需配置（均有默认值）：
- `MAX_UPLOAD_BYTES`：上传文件大小上限（字节）
- `ALLOWED_ORIGINS`：CORS 允许来源（逗号分隔）
- `HTTP_PROXY / HTTPS_PROXY`：代理设置（系统会尝试自动识别）

---

## 安全与合规提示

- 仅用于合法、合规、授权账号操作
- 请勿用于任何批量骚扰、违规引流或侵权内容分发
- 账号登录态文件（`.profiles/`、`.storage_states/`）属于敏感数据，切勿提交到公开仓库

---

## 开发与调试建议

- Windows 下建议使用虚拟环境（Python 3.10）
- 若遇到 SSL/代理问题，可检查系统代理配置
- 推荐在开发环境先用少量账号验证流程稳定性

---

## 开源协议

本项目使用 **MIT License**，详见 `LICENSE` 文件。

---

## 致谢

- FastAPI、Playwright、Uvicorn 等优秀开源项目
