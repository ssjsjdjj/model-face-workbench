"""Volcengine Ark JSON adapter. Image generation happens at Seedream, not here."""
from __future__ import annotations
import base64
import io
import math
from pathlib import Path
from urllib.parse import urlparse
import requests
from PIL import Image, ImageOps

ENDPOINT = 'https://ark.cn-beijing.volces.com/api/v3/images/generations'
MODEL = 'doubao-seedream-5-5-261028'
SIZES = {'1K': 1024, '1.5K': 1536, '2K': 2048}
MAX_IMAGE_BYTES = 30 * 1024 * 1024
MAX_OUTPUT_BYTES = 80 * 1024 * 1024


def validate_endpoint(endpoint):
    parsed = urlparse(endpoint)
    local = parsed.scheme == 'http' and parsed.hostname in ('127.0.0.1', 'localhost')
    official = parsed.scheme == 'https' and parsed.hostname == 'ark.cn-beijing.volces.com' and parsed.port in (None, 443)
    if not (local or official) or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Seedream 接口须为火山方舟北京官方地址')
    if not local and parsed.path != '/api/v3/images/generations':
        raise ValueError('Seedream 接口路径应为 /api/v3/images/generations')


def output_size(size, resolution='2K'):
    if resolution not in SIZES:
        raise ValueError('Seedream 分辨率请选择 1K、1.5K 或 2K')
    width, height = size
    ratio = width / height
    if not 1 / 16 <= ratio <= 16:
        raise ValueError('工作区宽高比超出 Seedream 的 1:16 至 16:1 范围')
    side = SIZES[resolution]
    # Explicit dimensions preserve the scene's aspect ratio. No face stretching.
    w = max(16, round(side * math.sqrt(ratio) / 8) * 8)
    h = max(16, round(side / math.sqrt(ratio) / 8) * 8)
    if not 921600 <= w * h <= 4624220:
        raise ValueError('Seedream 目标尺寸超出当前分辨率范围')
    return f'{w}x{h}'


def encode_image(path):
    with Image.open(path) as original:
        image = ImageOps.exif_transpose(original).convert('RGB')
    w, h = image.size
    if min(w, h) < 15 or not 1 / 16 <= w / h <= 16:
        raise ValueError('有参考图尺寸或宽高比不符合 Seedream 要求，请调整参考裁切副本')
    if w * h > 36_000_000:
        raise ValueError('单张输入超过 Seedream 的 3600 万像素限制，请缩小输入副本')
    output = io.BytesIO()
    image.save(output, format='PNG')
    blob, kind = output.getvalue(), 'png'
    if len(blob) > MAX_IMAGE_BYTES:
        output = io.BytesIO()
        image.save(output, format='JPEG', quality=95, subsampling=0)
        blob, kind = output.getvalue(), 'jpeg'
    if len(blob) > MAX_IMAGE_BYTES:
        raise ValueError('单张输入超过 Seedream 的 30MB 限制，请缩小输入副本')
    return f'data:image/{kind};base64,' + base64.b64encode(blob).decode('ascii')


def build_payload(task, config):
    paths = [task['original_path']]
    basis = task.get('identity_basis_path')
    if basis:
        paths.append(basis)
    paths.extend(task['reference_paths'])
    if not task['reference_paths']:
        raise ValueError('请先绑定模特身份参考')
    if len(paths) > 10:
        raise ValueError('Seedream 最多接收 10 张输入图（含原图与 A 身份基准），请精简本人物参考组')
    with Image.open(paths[0]) as image:
        target = output_size(ImageOps.exif_transpose(image).size, config.get('resolution', '2K'))
    snapshot = task['snapshot']
    identity = ('图2是已通过身份和姿态复核的A基准，图3起为同一模特的实拍身份参考。'
                if basis else '图2起为同一模特的实拍身份参考。')
    prompt = ('只编辑图1中目标人物的面部，保持图1构图和宽高比。' + identity +
        '图1负责头部俯仰、转头、侧倾、视线、光照和遮挡；参考只提供身份与五官结构。' +
        '原图姿态：' + snapshot.get('pose', '') + '。' +
        '效果：' + snapshot['effect']['prompt'] +
        '完整还原可见眉眼鼻嘴和必要下颌，保留年龄感、自然肤质与牙齿。' +
        '保持帽子、头发、耳颈、衣服、商品标识、手臂、道具、背景及其他人物不变。'
        '不露出被遮住的五官，面部与耳颈光色一致。输出单张照片，不拼图、不加文字。')
    if task.get('repair'):
        prompt += '仅返修：' + task['repair'].get('reason', '')
    return {'model': config.get('model') or MODEL, 'prompt': prompt,
        'image': [encode_image(path) for path in paths], 'size': target,
        'output_format': 'png', 'background': 'opaque',
        'response_format': 'b64_json', 'watermark': True}


def service_error(response, key):
    hints = {400:'参数或输入图片不符合要求', 401:'API Key 无效或已失效，请重新填写方舟密钥',
        402:'账户余额或额度不足，请检查火山方舟计费状态',
        403:'模型尚未开通或密钥没有对应项目权限',
        404:'模型 ID 或接口不存在，请核对开通的 Seedream 模型',
        429:'调用频率或额度达到限制，请稍后手动重试'}
    code = ''
    try:
        error = response.json().get('error', {})
        if isinstance(error, dict):
            code = str(error.get('code', ''))[:100].replace(key, '[redacted]')
    except (ValueError, AttributeError):
        pass
    hint = hints.get(response.status_code, '服务暂时异常，请稍后核对后重试')
    return ValueError(f'Seedream {response.status_code}：{hint}' + (f'（{code}）' if code else ''))


def download_image(url):
    # Download only the image, without forwarding the API credential.
    for _ in range(4):
        if urlparse(url).scheme != 'https':
            raise ValueError('Seedream 返回的图片链接不是 HTTPS')
        response = requests.get(url, timeout=(20, 120), stream=True, allow_redirects=False)
        try:
            if response.is_redirect:
                from urllib.parse import urljoin
                url = urljoin(url, response.headers.get('Location', ''))
                continue
            response.raise_for_status()
            output = bytearray()
            for chunk in response.iter_content(1024 * 1024):
                output.extend(chunk)
                if len(output) > MAX_OUTPUT_BYTES:
                    raise ValueError('Seedream 返回图片超过 80MB')
            return bytes(output)
        finally:
            response.close()
    raise ValueError('Seedream 图片链接重定向过多')


def generate(task, config, key):
    if not key:
        raise ValueError('请先在服务设置中填写火山方舟 API Key')
    endpoint = config.get('endpoint') or ENDPOINT
    validate_endpoint(endpoint)
    payload = build_payload(task, config)
    try:
        response = requests.post(endpoint, headers={'Authorization':'Bearer ' + key},
            json=payload, timeout=(20, 300), allow_redirects=False)
    except requests.Timeout:
        raise ValueError('Seedream 请求超时，服务可能已收到任务；请核对方舟调用记录后再重试') from None
    except requests.RequestException:
        raise ValueError('无法连接火山方舟，请检查网络和接口地址') from None
    if not response.ok or response.is_redirect:
        raise service_error(response, key)
    try:
        body = response.json()
    except ValueError:
        raise ValueError('Seedream 返回了无法解析的响应') from None
    if not isinstance(body, dict) or body.get('error'):
        raise service_error(response, key)
    items = body.get('data', [])
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        raise ValueError('Seedream 未返回图片，未把任务标为完成')
    entry = items[0]
    if entry.get('b64_json'):
        try:
            blob = base64.b64decode(entry['b64_json'], validate=True)
        except (ValueError, TypeError):
            raise ValueError('Seedream 返回的图片编码无效') from None
    elif entry.get('url'):
        try:
            blob = download_image(entry['url'])
        except requests.RequestException:
            raise ValueError('Seedream 图片下载失败，请核对方舟调用记录；不自动重复生成') from None
    else:
        raise ValueError('Seedream 返回结果中没有可用图片')
    if len(blob) > MAX_OUTPUT_BYTES:
        raise ValueError('Seedream 返回图片超过 80MB')
    try:
        with Image.open(io.BytesIO(blob)) as image:
            dimensions = list(image.size)
            if image.width * image.height > 36_000_000:
                raise ValueError('输出图片尺寸过大')
            image.verify()
    except (OSError, SyntaxError):
        raise ValueError('Seedream 返回的文件不是有效图片') from None
    receipt = {'provider':'seedream', 'model':str(body.get('model', payload['model'])).replace(key,'[redacted]'),
        'request_id':str(response.headers.get('x-tt-logid') or body.get('request_id') or body.get('id') or '')[:200].replace(key,'[redacted]'),
        'requested_size':payload['size'], 'output_size':dimensions}
    usage = body.get('usage', {})
    if isinstance(usage, dict):
        receipt['usage'] = {k:v for k,v in usage.items() if isinstance(v,(int,float)) and isinstance(k,str) and len(k)<60}
    return blob, receipt
