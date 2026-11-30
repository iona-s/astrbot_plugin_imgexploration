"""图片搜索插件常量定义."""

# ==============================================================================
# 网络请求相关
# ==============================================================================

# HTTP 请求超时时间 (秒)
HTTP_TIMEOUT_SECONDS = 30

# 下载图片超时时间 (秒)
IMAGE_DOWNLOAD_TIMEOUT = 20

# 单次下载内容上限 (字节)，防止异常大的响应耗尽内存
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024

# Catbox 图床单文件上传上限 (字节)；本地图片的读取上限与其一致
CATBOX_MAX_UPLOAD_BYTES = 200 * 1024 * 1024

# 请求搜图 API、下载图片和上传图床时使用的浏览器 User-Agent
DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"

# 是否允许读取本地文件的默认值
DEFAULT_ALLOW_LOCAL_FILE_ACCESS = False
# AstrBot 4.26 起会把非 OneBot 平台的图片先下载到 data/temp
DEFAULT_ALLOW_ASTRBOT_TEMP_IMAGES = False

# ==============================================================================
# 自建图床
# ==============================================================================

# 自建图床默认关闭：需要宿主提供可公网访问的静态目录
DEFAULT_IMAGE_HOST_ENABLE = False
DEFAULT_IMAGE_HOST_PUBLIC_BASE_URL = ""
DEFAULT_IMAGE_HOST_DIRECTORY = ""
# 默认先用 QQ 自己的图床地址：部分网关无法上传转发节点内的图片
DEFAULT_IMAGE_HOST_PREFER_LOCAL_URLS = False

# ==============================================================================
# 图片上下文
# ==============================================================================

DEFAULT_IMAGE_CONTEXT_ISOLATION = "session"
DEFAULT_MAX_IMAGES_PER_SESSION = 20
DEFAULT_IMAGE_CONTEXT_TTL_SECONDS = 0
DEFAULT_MAX_IMAGE_CONTEXT_SESSIONS = 200

# LLM 搜图结果展示模式默认值，与旧版关闭静默模式时的行为一致
DEFAULT_LLM_TOOL_RESPONSE_MODE = "results_with_summary"

# ==============================================================================
# SauceNAO 策略
# ==============================================================================

# SauceNAO API 地址
SAUCENAO_BASE_URL = "https://saucenao.com/search.php"

# SauceNAO 默认结果上限
DEFAULT_SAUCENAO_MAX_RESULTS = 3

# SauceNAO 默认相似度阈值 (%)
DEFAULT_SAUCENAO_SIMILARITY_THRESHOLD = 40

# ==============================================================================
# Google Lens 策略
# ==============================================================================

# SerpAPI 基础 URL
SERPAPI_BASE_URL = "https://serpapi.com"

# SerpAPI 图片上传接口，返回的 image_id 10 分钟内有效；仅接受 JPG、PNG、WebP
SERPAPI_IMAGE_UPLOAD_URL = f"{SERPAPI_BASE_URL}/image"
SERPAPI_MAX_UPLOAD_BYTES = 500 * 1000

# Google Lens 默认结果上限
DEFAULT_GOOGLE_LENS_MAX_RESULTS = 5

# Google Lens 搜索选项默认值；搜索类型与旧版不发送 type 时 SerpAPI 的默认值一致
DEFAULT_GOOGLE_LENS_SEARCH_TYPE = "all"
DEFAULT_GOOGLE_LENS_LANGUAGE = "zh-cn"
DEFAULT_GOOGLE_LENS_COUNTRY = ""
DEFAULT_GOOGLE_LENS_SAFE_SEARCH = False
DEFAULT_GOOGLE_LENS_AUTO_CROP = False
DEFAULT_GOOGLE_LENS_NO_CACHE = False
# 图片不满足 SerpAPI 上传限制时：压缩后上传，或上传到图床后按地址搜索
GOOGLE_LENS_UNSUPPORTED_IMAGE_COMPRESS = "compress"
GOOGLE_LENS_UNSUPPORTED_IMAGE_HOST = "image_host"
DEFAULT_GOOGLE_LENS_UNSUPPORTED_IMAGE = GOOGLE_LENS_UNSUPPORTED_IMAGE_COMPRESS

# ==============================================================================
# Ascii2d 策略
# ==============================================================================

# Ascii2d 基础 URL
ASCII2D_BASE_URL = "https://ascii2d.net"

# Ascii2d 搜索 URL
ASCII2D_SEARCH_URI_URL = f"{ASCII2D_BASE_URL}/search/uri"
ASCII2D_SEARCH_FILE_URL = f"{ASCII2D_BASE_URL}/search/file"

# Ascii2d 默认结果上限
DEFAULT_ASCII2D_BOVW_MAX_RESULTS = 3
DEFAULT_ASCII2D_COLOR_MAX_RESULTS = 2

# ==============================================================================
# trace.moe
# ==============================================================================

TRACE_MOE_SEARCH_URL = "https://api.trace.moe/search"
DEFAULT_ENABLE_TRACE_MOE = False
DEFAULT_TRACE_MOE_INCLUDE_IN_DEFAULT = False
DEFAULT_TRACE_MOE_SIMILARITY_THRESHOLD = 90
DEFAULT_TRACE_MOE_CUT_BORDERS = True
DEFAULT_TRACE_MOE_MAX_RESULTS = 3

# ==============================================================================
# 策略名称映射
# ==============================================================================

# 策略名称映射 (小写 -> 策略类名关键字)
STRATEGY_ALIAS_MAP = {
    "saucenao": "SauceNAO",
    "sauce": "SauceNAO",
    "google": "Google Lens",
    "googlelens": "Google Lens",
    # 命令参数按空白分隔时，“Google Lens” 会被拆成 google 和 lens
    "lens": "Google Lens",
    "ascii2d": "Ascii2d",
    "ascii": "Ascii2d",
    "2d": "Ascii2d",
    "anime": "trace.moe",
    "trace": "trace.moe",
    "tracemoe": "trace.moe",
    "whatanime": "trace.moe",
}
