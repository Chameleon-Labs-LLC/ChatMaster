# Multimodal File Support for ChatMaster Bot

*Implementation Date: 2025-10-11*
*Updated: 2025-10-11 (Added document support)*

## Overview

ChatMaster supports sending files to LLM models with multimodal capabilities. Users can attach images, PDFs, text files, and code files to their messages, and the bot will process them appropriately for the LLM.

## Features

### Supported Image Formats
- PNG (`.png`)
- JPEG (`.jpg`, `.jpeg`)
- GIF (`.gif`)
- WebP (`.webp`)
- BMP (`.bmp`)
- TIFF (`.tiff`, `.tif`)

### Supported Document Formats
- **PDFs**: `.pdf` (sent as base64-encoded documents)
- **Text files**: `.txt`, `.md` (extracted and sent as text)
- **Code files**: `.py`, `.js`, `.ts`, `.java`, `.c`, `.cpp`, `.cs`, `.rb`, `.go`, `.rs`
- **Data files**: `.json`, `.xml`, `.csv`, `.html`

### Specifications
- **Maximum file size**:
  - Images: 20MB per file
  - Documents: 10MB per file
- **Multiple files**: Can attach multiple files in a single message
- **Mixed types**: Can combine images, documents, and text in the same message

### Provider Support

The following LLM providers support vision/multimodal requests:

- **OpenAI**: GPT-4 Vision, GPT-4o, GPT-4-Turbo (with vision)
- **Anthropic**: Claude 3 Opus, Claude 3.5 Sonnet, Claude 3 Haiku (all have vision)
- **Google**: Gemini Pro Vision, Gemini 2.0 Flash, other Gemini vision models

## How It Works

### User Experience

1. User mentions the bot in a Discord message
2. User attaches one or more images (supported formats)
3. User includes optional text prompt (e.g., "What's in this image?")
4. Bot downloads, processes, and sends images to the LLM
5. Bot responds with the LLM's analysis

### Example Usage

**Images:**
```
@ChatMaster What objects do you see in this image?
[Attaches: photo.jpg]
```

**PDFs:**
```
@ChatMaster Summarize this document
[Attaches: report.pdf]
```

**Code Review:**
```
@ChatMaster Review this code and suggest improvements
[Attaches: main.py]
```

**Multiple Files:**
```
@ChatMaster Compare these implementations
[Attaches: version1.py, version2.py]
```

**Mixed Content:**
```
@ChatMaster Explain this diagram and the related code
[Attaches: architecture.png, implementation.py]
```

### Error Handling

The bot will notify users if:
- File format is unsupported
- File is too large (>20MB for images, >10MB for documents)
- Download fails
- The configured LLM model doesn't support the file type

## Implementation Architecture

### Components

#### 1. `app/image_utils.py` (UPDATED)
Utility module for file processing (images and documents):
- `get_mime_type(filename)`: Detects MIME type from filename
- `is_supported_image(mime_type)`: Checks if image format is supported
- `is_supported_document(mime_type)`: Checks if document format is supported
- `is_supported_file(mime_type)`: Checks if any supported format
- `download_attachment(url, max_size)`: Async download with size limits
- `encode_image_base64(image_data)`: Base64 encoding for images
- `create_image_content(image_data, mime_type, text)`: Creates image content structure
- `create_document_content(file_data, mime_type, filename)`: Creates document content (text extraction or base64)

#### 2. `app/discord_client.py` (UPDATED)
Discord message handler now:
- Detects image attachments in messages
- Downloads and processes supported images
- Creates multimodal message content arrays
- Handles errors and notifies users
- Logs image processing activity

**Location**: `discord_client.py:6093-6130` (attachment processing - images and documents)
**Location**: `discord_client.py:6349-6388` (multimodal message construction)

#### 3. `app/llm_client.py` (UPDATED)
LLM client enhancements:
- Updated type hints to support `List[Dict[str, Any]]` for messages
- Handles both string and array content in messages
- Extracts text from multimodal content for search queries
- Formats multimodal content properly in logs (shows `[IMAGE]` tags)

**Key changes**:
- `complete()` method now accepts messages with `content` as either `str` or `list`
- Logging handles multimodal content gracefully
- Web search feature extracts text from multimodal messages

### Message Format

The implementation follows the OpenAI/litellm standard for multimodal content:

```python
{
    "role": "user",
    "content": [
        {
            "type": "text",
            "text": "What's in this image?"
        },
        {
            "type": "image_url",
            "image_url": {
                "url": "data:image/png;base64,iVBORw0KGg..."
            }
        }
    ]
}
```

## Configuration

### Requirements
All required dependencies are already in `requirements.txt`:
- `aiohttp>=3.9.0` - For async image downloads
- `litellm>=1.43.0` - For multimodal LLM support
- `discord.py>=2.4.0` - For Discord attachment handling

### Model Configuration
Ensure your `config.yaml` uses a vision-capable model:

```yaml
llm:
  model: "gpt-4o"  # or "claude-sonnet-4-6", "gemini-2.0-flash-exp", etc.
  openai_api_key: "your-key"
  # ... other settings
```

## Testing

### Manual Testing

1. **Start the bot**: `python main.py`
2. **In Discord**: Mention the bot with an image
3. **Verify**: Bot should respond with image analysis

### Test Cases

#### Test 1: Single Image with Text
```
@ChatMaster describe this image in detail
[Attach: sample_image.png]
```
**Expected**: Bot analyzes the image and provides detailed description

#### Test 2: Multiple Images
```
@ChatMaster compare these images
[Attach: image1.jpg, image2.jpg]
```
**Expected**: Bot analyzes both images and compares them

#### Test 3: Image Only (No Text)
```
@ChatMaster
[Attach: photo.png]
```
**Expected**: Bot analyzes the image with default prompt

#### Test 4: PDF Document
```
@ChatMaster Summarize this
[Attach: document.pdf]
```
**Expected**: Bot analyzes the PDF and provides summary

#### Test 5: Code Review
```
@ChatMaster Review this code
[Attach: script.py]
```
**Expected**: Bot reviews the code and provides feedback

#### Test 6: Unsupported Format
```
@ChatMaster
[Attach: video.mp4]
```
**Expected**: Bot responds: "Unsupported attachment type. Please send: images (...), documents (PDF), or text files (...)."

#### Test 7: Large File
```
@ChatMaster
[Attach: huge_file_30mb.pdf]
```
**Expected**: Bot responds: "⚠️ Could not process 'huge_file_30mb.pdf': File too large..."

## Logging

File processing is logged at various levels:

```
INFO: Processing image attachment: photo.jpg (image/jpeg)
INFO: Successfully downloaded image: photo.jpg (1234567 bytes)
INFO: Processing document attachment: report.pdf (application/pdf)
INFO: Successfully downloaded document: report.pdf (234567 bytes)
INFO: Created multimodal message with 1 image(s) and 1 document(s)
WARNING: Failed to download attachment large.pdf: File too large: 15000000 bytes (max 10485760)
```

## Limitations

1. **Model capabilities**: Not all models support all file types (PDFs work best with Claude and Gemini)
2. **Rate limits**: File processing uses more tokens and may hit rate limits faster
3. **Context window**: Large/multiple files consume significant context
4. **Download timeout**: 30 seconds per file (configurable in `image_utils.py`)
5. **Text extraction**: Text files are embedded in markdown code blocks (uses tokens)
6. **.docx not supported**: Word documents need to be converted to PDF or plain text first

## Future Enhancements

Possible improvements:
- [ ] Image resizing to reduce token usage
- [ ] Caching of processed files
- [ ] Support for URLs (not just attachments)
- [ ] Video/GIF frame extraction
- [ ] OCR for scanned PDFs
- [ ] .docx support (requires python-docx)
- [ ] Excel/spreadsheet support (.xlsx)
- [ ] Archive extraction (.zip, .tar.gz)
- [ ] Image generation integration (DALL-E, Midjourney, etc.)

## Security Considerations

- Files are downloaded from Discord CDN (trusted source)
- Size limits prevent memory exhaustion (20MB images, 10MB documents)
- Timeout prevents hanging downloads
- MIME type validation prevents malicious file uploads
- Text files are sanitized and wrapped in code blocks
- Base64 encoding ensures safe transmission
- No code execution - files are only read and sent to LLM

## References

- [litellm Vision Documentation](https://docs.litellm.ai/docs/completion/vision)
- [OpenAI Vision Guide](https://platform.openai.com/docs/guides/vision)
- [Anthropic Claude Vision](https://docs.anthropic.com/claude/docs/vision)
- [Google Gemini Multimodal](https://ai.google.dev/tutorials/multimodal)
