import os
import cv2
import base64
import json
import asyncio
import logging
from typing import List, Dict, Any, Tuple
from duckduckgo_search import DDGS
import db

logger = logging.getLogger("AIHelper")

# Helper to extract keyframes from video using OpenCV
def extract_video_keyframes(video_path: str, num_frames: int = 3) -> List[bytes]:
    """
    Extracts a specified number of keyframes from the video at regular intervals,
    resizes them to maximum 640px dimension, and returns them as a list of JPEG bytes.
    """
    logger.info(f"Extracting {num_frames} keyframes from {video_path}")
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"Video file not found: {video_path}")
        
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise IOError(f"Could not open video file: {video_path}")
        
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if total_frames <= 0:
        cap.release()
        raise IOError("Video has 0 frames or invalid format")
        
    # Pick frame indices (e.g. at 15%, 50%, 85% of video)
    indices = []
    if num_frames == 1:
        indices = [total_frames // 2]
    else:
        # Uniform distribution with margin from start and end
        step = total_frames // (num_frames + 1)
        indices = [step * (i + 1) for i in range(num_frames)]
        
    frames_bytes = []
    for idx in indices:
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ret, frame = cap.read()
        if not ret or frame is None:
            continue
            
        # Downscale frame if too large to save bandwidth and cost
        h, w = frame.shape[:2]
        max_dim = 640
        if w > max_dim or h > max_dim:
            if w > h:
                new_w = max_dim
                new_h = int(h * (max_dim / w))
            else:
                new_h = max_dim
                new_w = int(w * (max_dim / h))
            frame = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_AREA)
            
        # Encode to JPEG bytes
        success, encoded_img = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        if success:
            frames_bytes.append(encoded_img.tobytes())
            
    cap.release()
    logger.info(f"Successfully extracted {len(frames_bytes)} frames")
    return frames_bytes

# --- COPYWRITING OPTIMIZATION AI ENGINE ---

async def run_text_optimize(text: str) -> str:
    """
    Optimizes the text description for Douyin grid using the configured copy AI engine.
    """
    provider = db.get_system_config("ai_optimize_provider", "duckduckgo")
    api_key = db.get_system_config("ai_optimize_key", "")
    base_url = db.get_system_config("ai_optimize_base_url", "")
    model_name = db.get_system_config("ai_optimize_model", "")
    
    prompt = f"""你是一个资深的抖音爆款操盘手。请将用户的简单描述扩写为具有‘网感’的抖音视频文案，适当加入 emoji，并在末尾添加 3-5 个热门相关话题（带 # 号）。
要求：
1. 直接输出最终的文案内容，不要包含任何如“好的”、“这是优化后的文案”等解释。
2. 不要使用引号包裹回复。
3. 风格必须吸引眼球、能够引发用户共鸣或好奇心。

用户的原始描述是：
{text}"""

    # Route request to provider
    if provider == "duckduckgo":
        logger.info("Using DuckDuckGo Search AI for copywriting optimization")
        try:
            # Run in threadpool to avoid blocking event loop
            result = await asyncio.to_thread(DDGS().chat, prompt, model="gpt-4o-mini")
            if result:
                return result.strip()
        except Exception as e:
            logger.error(f"DuckDuckGo AI failed: {e}")
            raise RuntimeError(f"免费 DDG AI 服务暂时不可用: {str(e)}")
            
    elif provider == "openai" or provider == "deepseek":
        logger.info(f"Using OpenAI-compatible provider ({provider}) for copywriting optimization")
        if not api_key:
            raise ValueError(f"{provider.upper()} API 密钥未配置，请前往设置面板配置！")
            
        from openai import AsyncOpenAI
        # Set default base URL for DeepSeek if empty
        actual_base = base_url if base_url else ("https://api.deepseek.com" if provider == "deepseek" else "https://api.openai.com/v1")
        actual_model = model_name if model_name else ("deepseek-chat" if provider == "deepseek" else "gpt-4o-mini")
        
        try:
            client = AsyncOpenAI(api_key=api_key, base_url=actual_base)
            completion = await client.chat.completions.create(
                model=actual_model,
                messages=[
                    {"role": "user", "content": prompt}
                ]
            )
            return completion.choices[0].message.content.strip()
        except Exception as e:
            logger.error(f"OpenAI-compatible optimization failed: {e}")
            raise RuntimeError(f"AI 服务调用失败 ({provider}): {str(e)}")
            
    elif provider == "gemini":
        logger.info("Using Google Gemini API for copywriting optimization")
        if not api_key:
            raise ValueError("Gemini API 密钥未配置，请前往设置面板配置！")
            
        try:
            from google import genai
            from google.genai import types
            
            client_args = {"api_key": api_key}
            if base_url:
                client_args["http_options"] = types.HttpOptions(base_url=base_url)
                
            client = genai.Client(**client_args)
            actual_model = model_name if model_name else "gemini-2.5-flash"
            
            response = await asyncio.to_thread(
                client.models.generate_content,
                model=actual_model,
                contents=prompt
            )
            return response.text.strip()
        except Exception as e:
            logger.error(f"Gemini AI optimization failed: {e}")
            raise RuntimeError(f"Gemini AI 调用失败: {str(e)}")
            
    else:
        raise ValueError(f"不支持的 AI 服务商: {provider}")

# --- MULTIMODAL VIDEO ANALYSIS AI ENGINE ---

async def run_video_analysis(video_path: str) -> Dict[str, Any]:
    """
    Analyzes keyframes extracted from the video and generates a Title and Description.
    """
    provider = db.get_system_config("ai_vision_provider", "local_mock")
    api_key = db.get_system_config("ai_vision_key", "")
    base_url = db.get_system_config("ai_vision_base_url", "")
    model_name = db.get_system_config("ai_vision_model", "")
    
    # Always extract keyframes to return to frontend for cover selection
    try:
        frames = extract_video_keyframes(video_path, num_frames=3)
    except Exception as fe:
        logger.error(f"Failed to extract video frames: {fe}")
        frames = []
        
    frames_b64 = [base64.b64encode(f).decode('utf-8') for f in frames]
    
    result = {}
    
    # 1. Check if mock/local engine is configured
    if provider == "local_mock":
        logger.info("Using Local Mock AI for video analysis")
        filename = os.path.basename(video_path)
        name_without_ext = os.path.splitext(filename)[0]
        # Make a friendly title by replacing separators
        clean_title = name_without_ext.replace("_", " ").replace("-", " ").strip()
        if len(clean_title) > 25:
            clean_title = clean_title[:25] + "..."
            
        result = {
            "title": f"精选视频：{clean_title}",
            "description": f"分享一段有趣的视频【{name_without_ext}】。生活就该记录下来！快艾特你的小伙伴一起来看吧！✨ #日常记录 #生活分享 #美好生活"
        }
    else:
        if not frames:
            raise RuntimeError("未能从视频中提取出有效的关键帧进行图像识别")
            
        prompt = """你是一个视频内容分析助手。上面是从视频中提取的3张关键帧。请分析视频的画面、场景和主题，自动生成适合在抖音发布的：
1. 作品标题（30字以内，要有吸引力，不要带任何#话题标签）
2. 作品描述与简介（1000字以内，包含3-5个与视频内容强相关的热门#话题）

要求：必须返回严格的 JSON 格式，包含 "title" 和 "description" 两个字段，不要包含任何 markdown 标记（如 ```json ），直接输出原始 JSON 字符串。格式示例：
{"title": "生成吸引人的标题", "description": "生成吸引人的描述与#标签"}"""

        # 3. Route request to provider
        if provider == "gemini":
            logger.info("Using Google Gemini Multimodal API for video analysis")
            if not api_key:
                raise ValueError("Gemini 视频识别 API 密钥未配置，请在设置中配置！")
                
            try:
                from google import genai
                from google.genai import types
                
                client_args = {"api_key": api_key}
                if base_url:
                    client_args["http_options"] = types.HttpOptions(base_url=base_url)
                    
                client = genai.Client(**client_args)
                actual_model = model_name if model_name else "gemini-2.5-flash"
                
                # Prepare contents with image Parts and Prompt text Part
                contents = []
                for frame_bytes in frames:
                    contents.append(types.Part.from_bytes(data=frame_bytes, mime_type='image/jpeg'))
                contents.append(prompt)
                
                response = await asyncio.to_thread(
                    client.models.generate_content,
                    model=actual_model,
                    contents=contents
                )
                
                result = parse_ai_json_response(response.text)
            except Exception as e:
                logger.error(f"Gemini video analysis failed: {e}")
                raise RuntimeError(f"Gemini 视频分析调用失败: {str(e)}")
                
        elif provider == "openai":
            logger.info("Using OpenAI Vision API for video analysis")
            if not api_key:
                raise ValueError("OpenAI 视频识别 API 密钥未配置，请在设置中配置！")
                
            from openai import AsyncOpenAI
            actual_base = base_url if base_url else "https://api.openai.com/v1"
            actual_model = model_name if model_name else "gpt-4o-mini"
            
            try:
                client = AsyncOpenAI(api_key=api_key, base_url=actual_base)
                
                # Build messages list containing base64 images
                content = [{"type": "text", "text": prompt}]
                for frame_bytes in frames:
                    b64_str = base64.b64encode(frame_bytes).decode('utf-8')
                    content.append({
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{b64_str}"
                        }
                    })
                    
                completion = await client.chat.completions.create(
                    model=actual_model,
                    messages=[
                        {"role": "user", "content": content}
                    ],
                    response_format={"type": "json_object"}
                )
                
                result = parse_ai_json_response(completion.choices[0].message.content)
            except Exception as e:
                logger.error(f"OpenAI vision analysis failed: {e}")
                raise RuntimeError(f"OpenAI 视频视觉识别失败: {str(e)}")
        else:
            raise ValueError(f"不支持的视频识别提供商: {provider}")

    result["keyframes"] = frames_b64
    return result

def parse_ai_json_response(text: str) -> Dict[str, str]:
    """
    Cleans up AI text response and parses it into JSON dict with keys title & description.
    """
    clean_text = text.strip()
    # Strip markdown block symbols if any
    if clean_text.startswith("```"):
        lines = clean_text.splitlines()
        if lines[0].startswith("```json") or lines[0].startswith("```"):
            clean_text = "\n".join(lines[1:-1])
            
    try:
        data = json.loads(clean_text)
        return {
            "title": data.get("title", "精彩分享").strip()[:30],
            "description": data.get("description", "精彩日常记录！#美好生活").strip()[:1000]
        }
    except Exception as e:
        logger.warning(f"Failed to parse AI JSON response: {e}. Raw text was: {text}")
        # Try regex extract fallback
        title = "精彩分享"
        description = clean_text
        
        # Simple heuristics
        if '"title":' in clean_text:
            try:
                import re
                t_match = re.search(r'"title"\s*:\s*"([^"]+)"', clean_text)
                if t_match:
                    title = t_match.group(1)
                d_match = re.search(r'"description"\s*:\s*"([^"]+)"', clean_text)
                if d_match:
                    description = d_match.group(1)
            except Exception:
                pass
                
        return {
            "title": title[:30],
            "description": description[:1000]
        }
