import hashlib
import json
import httpx
import os
from fastapi import FastAPI, Request, Header, HTTPException
from redis import Redis
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

app = FastAPI()

# Redis connection (host matches the Docker service name 'cache')
cache = Redis(host='cache', port=6379, decode_responses=True)

# Configuration for OpenAI-Compatible Providers
PROVIDERS = {
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "api_key": os.getenv("GEMINI_API_KEY")
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "api_key": os.getenv("GROQ_API_KEY")
    },
    "mistral": {
        "base_url": "https://api.mistral.ai/v1",
        "api_key": os.getenv("MISTRAL_API_KEY")
    },
    "nvidia": {
        "base_url": "https://integrate.api.nvidia.com/v1",
        "api_key": os.getenv("NVIDIA_API_KEY")
    }
}

def get_cache_key(payload):
    """Generate a unique hash based on the model and message content."""
    content = json.dumps(payload.get("messages", []))
    model = payload.get("model", "")
    return hashlib.sha256(f"{model}:{content}".encode()).hexdigest()

@app.post("/v1/chat/completions")
async def gateway(request: Request, x_gateway_key: str = Header(None)):
    # 1. AUTHENTICATION
    if not x_gateway_key:
        raise HTTPException(status_code=401, detail="Missing Gateway Key")

    body = await request.json()
    model = body.get("model", "").lower()
    
    # 2. CACHE CHECK
    cache_key = get_cache_key(body)
    cached = cache.get(cache_key)
    if cached:
        print(f"CACHE HIT: Returning cached response for {model}")
        return json.loads(cached)

    # 3. ROUTING LOGIC
    provider_key = None
    if "gemini" in model: 
        provider_key = "gemini"
    elif any(x in model for x in ["llama", "mixtral", "gemma"]) and "nvidia" not in model: 
        provider_key = "groq"
    elif "mistral" in model: 
        provider_key = "mistral"
    elif "nvidia" in model or "deepseek" in model: 
        provider_key = "nvidia"
    
    if not provider_key:
        raise HTTPException(status_code=400, detail="Unsupported model or provider")

    # 4. CALL PROVIDER
    try:
        config = PROVIDERS[provider_key]
        async with httpx.AsyncClient() as client:
            headers = {
                "Authorization": f"Bearer {config['api_key']}",
                "Content-Type": "application/json"
            }
            
            # GEMINI FIX: OpenAI-compatible endpoint doesn't want the "models/" prefix
            if provider_key == "gemini":
                body["model"] = body["model"].replace("models/", "")
            
            # NVIDIA FIX: Route legacy DeepSeek requests to the stable V3 ID
            if provider_key == "nvidia" and "deepseek" in model:
                 body["model"] = "deepseek-ai/deepseek-v3" 

            # UNIVERSAL URL JOINER: Ensure exactly one slash before 'chat/completions'
            base_url = config['base_url'].rstrip('/')
            final_url = f"{base_url}/chat/completions"

            print(f"Routing request to {provider_key} ({body['model']})")
            
            response = await client.post(
                final_url,
                json=body,
                headers=headers,
                timeout=30.0
            )
            
            if response.status_code != 200:
                print(f"PROVIDER ERROR ({provider_key}): {response.text}")
                # Raise the error so it is caught by the gateway's exception handler
                raise Exception(response.text)

            result = response.json()
            
            # 5. SAVE TO CACHE (Store for 1 hour)
            cache.setex(cache_key, 3600, json.dumps(result))
            
            return result

    except Exception as e:
        print(f"GATEWAY CRASH: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

if __name__ == "__main__":
    import uvicorn
    # Allow the app to run locally or inside Docker
    uvicorn.run(app, host="0.0.0.0", port=8000)