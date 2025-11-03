#!/usr/bin/env python3
"""
SkyAR Demo Server - Local Version
A FastAPI-based web interface for the SkyAR video sky replacement system
"""

import asyncio
import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from typing import List, Optional

import aiofiles
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel


# Initialize FastAPI app
app = FastAPI(title="SkyAR Demo", description="Dynamic Sky Replacement in Videos")

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Create directories for uploads and outputs (local paths)
UPLOAD_DIR = Path("./uploads")
OUTPUT_DIR = Path("./outputs")
UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

# Permet d'accéder aux images via /skybox/nom.jpg
app.mount("/skybox", StaticFiles(directory="skybox"), name="skybox")

# Mount static files and templates
templates = Jinja2Templates(directory="templates")

# Processing status storage (use file-based storage to persist across restarts)
import pickle
STATUS_FILE = Path("./skyar_processing_status.pkl")

def load_processing_status():
    """Load processing status from file"""
    try:
        if STATUS_FILE.exists():
            with open(STATUS_FILE, 'rb') as f:
                return pickle.load(f)
    except Exception as e:
        print(f"Error loading status: {e}")
    return {}

def save_processing_status():
    """Save processing status to file"""
    try:
        with open(STATUS_FILE, 'wb') as f:
            pickle.dump(processing_status, f)
    except Exception as e:
        print(f"Error saving status: {e}")

processing_status = load_processing_status()

# Available sky templates - Natural blue skies only
SKY_TEMPLATES = {
    "bluesky1": {
        "name": "Blue Sky with Clouds",
        "description": "Natural blue sky with white clouds",
        "file": "bluesky1.jpg"
    },
    "bluesky2": {
        "name": "Clear Blue Sky",
        "description": "Clear blue sky with wispy clouds",
        "file": "bluesky2.jpg"
    },
    "bluesky3": {
        "name": "Cloudy Blue Sky",
        "description": "Blue sky with scattered clouds",
        "file": "bluesky3.jpg"
    },
    "bluesky4": {
        "name": "Serene Blue Sky",
        "description": "Peaceful blue sky gradient",
        "file": "bluesky4.jpg"
    }
}


class ProcessingRequest(BaseModel):
    video_id: str
    sky_template: str
    auto_light_matching: bool = False
    relighting_factor: float = 0.1
    recoloring_factor: float = 0.6
    halo_effect: bool = True


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    """Serve the main demo page"""
    return templates.TemplateResponse("index.html", {
        "request": request,
        "sky_templates": SKY_TEMPLATES
    })


@app.post("/api/test-upload-size")
async def test_upload_size(file: UploadFile = File(...)):
    """Test endpoint to determine proxy upload limits"""
    try:
        content = await file.read()
        size = len(content)
        
        return {
            "success": True,
            "filename": file.filename,
            "size": size,
            "size_mb": round(size / (1024 * 1024), 2),
            "message": f"Upload successful - {file.filename} ({round(size / (1024 * 1024), 2)} MB)"
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.post("/api/upload-single")
async def upload_single_file(file: UploadFile = File(...)):
    """Upload a single file (for backward compatibility)"""
    
    try:
        # Validate file type
        if not file.filename:
            return {"success": False, "error": "No file provided"}
            
        file_extension = Path(file.filename).suffix.lower()
        
        # Define allowed file types
        video_extensions = ['.mp4', '.avi', '.mov', '.mkv', '.webm', '.flv', '.wmv']
        image_extensions = ['.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.tif', '.webp', '.heic', '.heif']
        allowed_extensions = video_extensions + image_extensions
        
        if file_extension not in allowed_extensions:
            return {"success": False, "error": f"Unsupported file type. Please upload a video ({', '.join(video_extensions)}) or image ({', '.join(image_extensions)}) file."}
        
        # Determine file type
        is_image = file_extension in image_extensions
        is_video = file_extension in video_extensions
        
        # Set appropriate size limits (4MB confirmed working in tests)
        if is_image:
            max_size = 10 * 1024 * 1024  # 4MB for images
            file_type = "image"
        else:
            max_size = 10 * 1024 * 1024  # 4MB for videos
            file_type = "video"
        
        # Generate unique ID for this upload
        video_id = str(uuid.uuid4())
        
        # Save uploaded file
        upload_path = UPLOAD_DIR / f"{video_id}{file_extension}"
        
        async with aiofiles.open(upload_path, 'wb') as f:
            content = await file.read()
            await f.write(content)
        
        # Validate file size based on type
        if len(content) == 0:
            return {"success": False, "error": "Uploaded file is empty"}
        
        if len(content) > max_size:
            size_limit = "4MB"
            return {"success": False, "error": f"File too large. Maximum size for {file_type}s is {size_limit}"}
        
        # Initialize processing status
        processing_status[video_id] = {
            "status": "uploaded",
            "filename": file.filename,
            "file_path": str(upload_path),
            "file_type": file_type,
            "progress": 0,
            "message": f"{file_type.title()} uploaded successfully"
        }
        
        results = [{
            "video_id": video_id,
            "filename": file.filename,
            "size": len(content),
            "file_type": file_type
        }]
    
        save_processing_status()
        # Lancer automatiquement le traitement après upload (test)
        from types import SimpleNamespace
        request = SimpleNamespace(
            video_id=video_id,
            sky_template="bluesky1",
            auto_light_matching=True,
            relighting_factor=0.1,
            recoloring_factor=0.6,
            halo_effect=True
        )
        asyncio.create_task(run_skyar_processing(video_id, request))

        
        return {
            "success": True,
            "files": results,
            "count": len(results)
        }
    
    except Exception as e:
        return {"success": False, "error": f"Upload failed: {str(e)}"}


@app.post("/api/upload")
async def upload_files(files: List[UploadFile] = File(...)):
    """Upload multiple video/image files for processing"""
    
    if len(files) > 10:
        return {"success": False, "error": "Maximum 10 files allowed"}
    
    results = []
    
    for file in files:
        try:
            # Validate file type
            if not file.filename:
                continue
                
            file_extension = Path(file.filename).suffix.lower()
            
            # Define allowed file types
            video_extensions = ['.mp4', '.avi', '.mov', '.mkv', '.webm', '.flv', '.wmv']
            image_extensions = ['.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.tif', '.webp', '.heic', '.heif']
            allowed_extensions = video_extensions + image_extensions
            
            if file_extension not in allowed_extensions:
                continue
            
            # Determine file type
            is_image = file_extension in image_extensions
            is_video = file_extension in video_extensions
            
            # Set appropriate size limits (4MB confirmed working in tests)
            if is_image:
                max_size = 10 * 1024 * 1024  # 4MB for images
                file_type = "image"
            else:
                max_size = 10 * 1024 * 1024  # 4MB for videos
                file_type = "video"
            
            # Generate unique ID for this upload
            video_id = str(uuid.uuid4())
            
            # Save uploaded file
            upload_path = UPLOAD_DIR / f"{video_id}{file_extension}"
            
            async with aiofiles.open(upload_path, 'wb') as f:
                content = await file.read()
                await f.write(content)
            
            # Validate file size based on type
            if len(content) == 0:
                continue
            
            if len(content) > max_size:
                continue
            
            # Initialize processing status
            processing_status[video_id] = {
                "status": "uploaded",
                "filename": file.filename,
                "file_path": str(upload_path),
                "file_type": file_type,
                "progress": 0,
                "message": f"{file_type.title()} uploaded successfully"
            }
            
            results.append({
                "video_id": video_id,
                "filename": file.filename,
                "size": len(content),
                "file_type": file_type
            })
        
        except Exception as e:
            print(f"Upload error: {e}")
            continue
    
    save_processing_status()

    # 🔁 Auto-launch processing for all uploaded files (images)
    from types import SimpleNamespace
    for result in results:
        video_id = result["video_id"]
        request = SimpleNamespace(
            video_id=video_id,
            sky_template="bluesky1",
            auto_light_matching=True,
            relighting_factor=0.1,
            recoloring_factor=0.6,
            halo_effect=True
        )
        asyncio.create_task(run_skyar_processing(video_id, request))

        # 🔗 Préparer les URLs API
        result["download_url"] = f"/api/download/{video_id}"
        result["status_url"] = f"/api/status/{video_id}"
        # 🔗 Et le chemin probable du résultat (result.jpg)
        result["expected_result_path"] = f"/outputs/{video_id}/result.jpg"

    save_processing_status()

    return {
        "success": True,
        "files": results,
        "count": len(results),
        "message": "Upload réussi, traitement lancé automatiquement !"
    }

from fastapi.responses import FileResponse

@app.get("/api/download/{video_id}")
async def download_result(video_id: str):
    if video_id not in processing_status:
        raise HTTPException(status_code=404, detail="File not found")

    info = processing_status[video_id]
    if info.get("status") != "completed":
        raise HTTPException(status_code=400, detail="Processing not completed")

    output_path = Path(info.get("output_path", ""))
    if not output_path.exists():
        raise HTTPException(status_code=404, detail="Processed file not found")

    # image ou vidéo
    if info.get("file_type") == "image":
        return FileResponse(output_path, media_type="image/jpeg", filename=f"skyar_result_{video_id}.jpg")
    else:
        return FileResponse(output_path, media_type="video/mp4", filename=f"skyar_result_{video_id}.mp4")





@app.post("/api/process-batch")
async def process_batch(
    video_ids: List[str] = Form(...),
    randomize_skybox: bool = Form(True),
    sky_template: str = Form(None),
    auto_light_matching: bool = Form(True),
    relighting_factor: float = Form(0.0),
    recoloring_factor: float = Form(0.1),
    halo_effect: bool = Form(True)
):
    """Start batch processing of multiple files - Sequential Processing"""
    
    import random
    
    batch_id = str(uuid.uuid4())
    successful_jobs = []
    
    # Initialize all files in the batch with pending status
    for video_id in video_ids:
        if video_id not in processing_status:
            continue
            
        # Assign skybox
        if randomize_skybox:
            selected_template = random.choice(list(SKY_TEMPLATES.keys()))
        else:
            selected_template = sky_template if sky_template else list(SKY_TEMPLATES.keys())[0]
        
        # Update status to pending
        processing_status[video_id]["status"] = "pending"
        processing_status[video_id]["message"] = f"Pending - Will process with {SKY_TEMPLATES[selected_template]['name']} sky..."
        processing_status[video_id]["batch_id"] = batch_id
        processing_status[video_id]["selected_skybox"] = selected_template
        processing_status[video_id]["progress"] = 0
        
        # Store processing request data for later use
        processing_status[video_id]["processing_request"] = {
            "sky_template": selected_template,
            "auto_light_matching": auto_light_matching,
            "relighting_factor": relighting_factor,
            "recoloring_factor": recoloring_factor,
            "halo_effect": halo_effect
        }
        
        successful_jobs.append(video_id)
    
    save_processing_status()
    
    # Start sequential processing in background
    asyncio.create_task(process_batch_sequentially(batch_id, successful_jobs))
    
    return {
        "success": True, 
        "message": f"Batch processing started for {len(successful_jobs)} files (sequential processing)",
        "batch_id": batch_id,
        "jobs": successful_jobs
    }


@app.get("/api/batch-status/{batch_id}")
async def get_batch_status(batch_id: str):
    """Get status of all files in a batch"""
    
    batch_files = {k: v for k, v in processing_status.items() if v.get("batch_id") == batch_id}
    
    if not batch_files:
        raise HTTPException(status_code=404, detail="Batch not found")
    
    return {
        "batch_id": batch_id,
        "total_files": len(batch_files),
        "completed": len([f for f in batch_files.values() if f["status"] == "completed"]),
        "processing": len([f for f in batch_files.values() if f["status"] == "processing"]),
        "failed": len([f for f in batch_files.values() if f["status"] == "error"]),
        "files": batch_files
    }


@app.post("/api/process/{video_id}")
async def process_file(video_id: str, request: Request):
    """Start AI processing manually after upload"""
    try:
        if video_id not in processing_status:
            return {"success": False, "error": "File not found"}

        status = processing_status[video_id]
        file_path = status.get("file_path")

        if not file_path or not os.path.exists(file_path):
            return {"success": False, "error": "Invalid file path"}

        # Récupère les paramètres envoyés depuis le front-end
        data = await request.json()
        sky_template = data.get("sky_template", "bluesky1")
        auto_light_matching = data.get("auto_light_matching", True)
        relighting_factor = data.get("relighting_factor", 0.1)
        recoloring_factor = data.get("recoloring_factor", 0.6)
        halo_effect = data.get("halo_effect", True)

        from types import SimpleNamespace
        import random
        if sky_template == "random":
            sky_template = random.choice(list(SKY_TEMPLATES.keys()))

        request_ns = SimpleNamespace(
            video_id=video_id,
            sky_template=sky_template,
            auto_light_matching=auto_light_matching,
            relighting_factor=relighting_factor,
            recoloring_factor=recoloring_factor,
            halo_effect=halo_effect
        )

        asyncio.create_task(run_skyar_processing(video_id, request_ns))
        return {"success": True, "message": f"Processing started for {video_id}"}

    except Exception as e:
        return {"success": False, "error": str(e)}



@app.get("/api/status/{video_id}")
async def get_status(video_id: str):
    """Get processing status for a video"""
    
    if video_id not in processing_status:
        raise HTTPException(status_code=404, detail="Video not found")
    
    status = processing_status[video_id]
    
    # If status shows processing but it's been a while, check if process is still running
    if status.get("status") == "processing":
        # Check if there's an actual skymagic process running for this video
        import subprocess
        try:
            result = subprocess.run(
                ["pgrep", "-f", f"skymagic.py.*{video_id}"],
                capture_output=True, text=True
            )
            if result.returncode != 0:  # No process found
                # Process completed but we missed it - check for output file
                demo_path = Path("./demo.mp4")
                if demo_path.exists():
                    output_dir = OUTPUT_DIR / video_id
                    final_output = output_dir / "result.mp4"
                    if not final_output.exists():
                        # Move the file
                        import shutil
                        shutil.move(str(demo_path), str(final_output))
                    
                    processing_status[video_id].update({
                        "status": "completed",
                        "progress": 100,
                        "message": "Sky replacement completed successfully!",
                        "output_path": str(final_output)
                    })
        except Exception as e:
            # If we can't check the process, just return current status
            pass
    
    return processing_status[video_id]


@app.post("/api/check-completion/{video_id}")
async def check_completion(video_id: str):
    """Manually check if processing is complete and update status"""
    
    if video_id not in processing_status:
        raise HTTPException(status_code=404, detail="Video not found")
    
    # Check if output file exists
    demo_path = Path("./demo.mp4")
    if demo_path.exists():
        output_dir = OUTPUT_DIR / video_id
        output_dir.mkdir(exist_ok=True)
        final_output = output_dir / "result.mp4"
        
        if not final_output.exists():
            # Move the file
            import shutil
            shutil.move(str(demo_path), str(final_output))
        
        processing_status[video_id].update({
            "status": "completed", 
            "progress": 100,
            "message": "Sky replacement completed successfully!",
            "output_path": str(final_output)
        })
        
        return {"success": True, "message": "Processing completed"}
    else:
        return {"success": False, "message": "Still processing"}


@app.get("/api/skybox/{filename}")
async def get_skybox_image(filename: str):
    """Serve skybox images for previews"""
    skybox_path = Path("./skybox") / filename
    if skybox_path.exists() and skybox_path.suffix.lower() in ['.jpg', '.jpeg', '.png']:
        return FileResponse(path=skybox_path, media_type="image/jpeg")
    else:
        raise HTTPException(status_code=404, detail="Skybox image not found")


@app.get("/api/templates")
async def get_sky_templates():
    """Get available sky templates"""
    return {"templates": SKY_TEMPLATES}


@app.post("/api/upload-skybox")
async def upload_skybox(file: UploadFile = File(...), skybox_name: str = Form(...)):
    """Upload a new skybox image"""
    
    try:
        # Validate skybox name
        valid_names = ["bluesky1", "bluesky2", "bluesky3", "bluesky4"]
        if skybox_name not in valid_names:
            return {"success": False, "error": f"Invalid skybox name. Must be one of: {valid_names}"}
        
        # Validate file type
        if not file.filename:
            return {"success": False, "error": "No file provided"}
            
        file_extension = Path(file.filename).suffix.lower()
        if file_extension not in ['.jpg', '.jpeg', '.png']:
            return {"success": False, "error": "Only JPG and PNG files are allowed"}
        
        # Save to skybox directory
        skybox_path = Path("./skybox") / f"{skybox_name}.jpg"
        
        async with aiofiles.open(skybox_path, 'wb') as f:
            content = await file.read()
            await f.write(content)
        
        return {
            "success": True,
            "message": f"Skybox {skybox_name} uploaded successfully",
            "filename": file.filename,
            "size": len(content)
        }
    
    except Exception as e:
        return {"success": False, "error": f"Upload failed: {str(e)}"}


@app.get("/upload-skybox", response_class=HTMLResponse)
async def upload_skybox_page(request: Request):
    """Serve the skybox upload page"""
    return templates.TemplateResponse("upload_skybox.html", {"request": request})


@app.get("/upload-test", response_class=HTMLResponse)
async def upload_test_page(request: Request):
    """Serve the upload test page for diagnostics"""
    return templates.TemplateResponse("upload_test.html", {"request": request})


@app.get("/test", response_class=HTMLResponse)
async def test_page(request: Request):
    """Serve a simple test page"""
    return templates.TemplateResponse("test.html", {"request": request})


async def run_skyar_processing(video_id: str, request: ProcessingRequest):
    """Run SkyAR processing in the background for both images and videos"""
    try:
        status = processing_status[video_id]
        input_path = Path(status["file_path"])
        file_type = status.get("file_type", "video")

        # 1) on fixe tout de suite le dossier de sortie
        output_dir = OUTPUT_DIR / video_id
        output_dir.mkdir(parents=True, exist_ok=True)

        # --------- PREPA INPUT ----------
        if file_type == "image":
            # skymagic veut un dossier en mode seq
            input_dir = Path(f"./temp_image_input_{video_id}")
            input_dir.mkdir(exist_ok=True)

            import shutil
            from PIL import Image

            img = Image.open(input_path)
            orig_width, orig_height = img.size

            max_4k_width, max_4k_height = 3840, 2160
            if orig_width <= max_4k_width and orig_height <= max_4k_height:
                out_width, out_height = orig_width, orig_height
                print(f"[{video_id}] Keeping original resolution: {out_width}x{out_height}")
            else:
                aspect_ratio = orig_width / orig_height
                if aspect_ratio > (max_4k_width / max_4k_height):
                    out_width = max_4k_width
                    out_height = int(max_4k_width / aspect_ratio)
                else:
                    out_height = max_4k_height
                    out_width = int(max_4k_height * aspect_ratio)
                print(f"[{video_id}] Scaling from {orig_width}x{orig_height} to {out_width}x{out_height}")

            # pair
            if out_width % 2 != 0:
                out_width -= 1
            if out_height % 2 != 0:
                out_height -= 1

            # on copie l'image uploadée dans le dossier input seq
            shutil.copy2(input_path, input_dir / input_path.name)

            input_mode = "seq"
            datadir = str(input_dir)
        else:
            # vidéo
            input_mode = "video"
            datadir = str(input_path)
            out_width, out_height = 640, 360

        # --------- PARAMS SKYBOX ----------
        if file_type == "image":
            if out_width >= 2560 or out_height >= 1440:
                skybox_center_crop = 0.8
                in_size_w = in_size_h = 512
            else:
                skybox_center_crop = 0.6
                in_size_w = in_size_h = 384
        else:
            skybox_center_crop = 0.5
            in_size_w = in_size_h = 384
        
        # Si la skybox est une des préconfigurées
        if request.sky_template in SKY_TEMPLATES:
            skybox_filename = SKY_TEMPLATES[request.sky_template]["file"]
        else:
            # sinon, on suppose que c’est un nom de fichier direct dans skybox/
            skybox_filename = f"{request.sky_template}.jpg"
            if not (Path("./skybox") / skybox_filename).exists():
                raise Exception(f"Skybox '{request.sky_template}' introuvable dans /skybox")



        # --------- CONFIG JSON POUR skymagic ----------
        config = {
            "net_G": "coord_resnet50",
            "ckptdir": "./checkpoints_G_coord_resnet50",
            "input_mode": input_mode,
            "datadir": datadir,
            "skybox": skybox_filename,
            "in_size_w": in_size_w,
            "in_size_h": in_size_h,
            "out_size_w": out_width,
            "out_size_h": out_height,
            "skybox_center_crop": skybox_center_crop,
            "auto_light_matching": request.auto_light_matching,
            "relighting_factor": request.relighting_factor,
            "recoloring_factor": request.recoloring_factor,
            "halo_effect": request.halo_effect,
            "output_dir": str(output_dir),
            "save_jpgs": True if file_type == "image" else False,
        }

        config_path = output_dir / "config.json"
        with open(config_path, "w") as f:
            json.dump(config, f, indent=2)

        # maj statut
        processing_status[video_id].update({
            "status": "processing",
            "progress": 10,
            "message": f"Processing {file_type} with {SKY_TEMPLATES[request.sky_template]['name']} sky..."
        })
        save_processing_status()

        # --------- LANCEMENT DU PROCESS EXTERNE ----------
        import sys
        cmd = [sys.executable, "skymagic.py", "--path", str(config_path)]

        process = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=".",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )

        async def monitor_progress():
            if file_type == "image":
                steps = [25, 50, 75, 90]
                base = 3
            else:
                steps = [15, 30, 45, 60, 75, 85, 92, 95, 97, 98]
                base = 15

            for i, p in enumerate(steps):
                if process.returncode is not None:
                    break
                await asyncio.sleep(base)
                if video_id in processing_status:
                    processing_status[video_id].update({
                        "progress": p,
                        "message": f"Processing {file_type}... ({p}%)"
                    })
                    save_processing_status()

        progress_task = asyncio.create_task(monitor_progress())

        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=300.0)
            print(">>> SKYAR STDOUT <<<")
            print(stdout.decode(errors="ignore"))
            print(">>> SKYAR STDERR <<<")
            print(stderr.decode(errors="ignore"))
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            raise Exception(f"Processing timed out for {video_id}")

        progress_task.cancel()

        print(f"[{video_id}] Process finished with code {process.returncode}")

        # --------- POST-TRAITEMENT (TRES IMPORTANT) ----------
        if process.returncode == 0:
            # on veut absolument POSSEDER un fichier outputs/<id>/result.jpg
            if file_type == "image":
                import glob
                # 1) pattern officiel qu'on a vu dans tes logs
                syneth_files = glob.glob(str(output_dir / "*syneth.jpg"))

                final_output = output_dir / "result.jpg"

                if syneth_files:
                    # on copie le premier
                    src = Path(syneth_files[0])
                    try:
                        shutil.copy2(src, final_output)
                    except Exception:
                        # fallback lecture/écriture
                        with open(src, "rb") as r, open(final_output, "wb") as w:
                            w.write(r.read())
                    print(f"[{video_id}] result.jpg created from {src.name}")
                else:
                    # parfois skymagic sort un autre nom → on prend le plus gros .jpg
                    all_jpgs = [p for p in output_dir.glob("*.jpg") if "input" not in p.name.lower() and "mask" not in p.name.lower()]
                    if all_jpgs:
                        all_jpgs.sort(key=lambda x: x.stat().st_size, reverse=True)
                        src = all_jpgs[0]
                        try:
                            shutil.copy2(src, final_output)
                        except Exception:
                            with open(src, "rb") as r, open(final_output, "wb") as w:
                                w.write(r.read())
                        print(f"[{video_id}] result.jpg created from fallback {src.name}")
                    else:
                        raise Exception(f"No output image generated in {output_dir}")

            else:
                # vidéo : on déplace demo.mp4
                demo_path = Path("./demo.mp4")
                if demo_path.exists():
                    final_output = output_dir / "result.mp4"
                    demo_path.replace(final_output)
                else:
                    raise Exception("Output video not generated")

            # ✅ ICI on met dans le statut le chemin ET les URLs pour le front
            processing_status[video_id].update({
                "status": "completed",
                "progress": 100,
                "message": "Sky replacement completed successfully!",
                "output_path": str(final_output),
                "download_url": f"/api/download/{video_id}",
                "status_url": f"/api/status/{video_id}",
            })
            save_processing_status()

            # petit ménage
            if file_type == "image" and "input_dir" in locals():
                shutil.rmtree(input_dir, ignore_errors=True)

        else:
            raise Exception(f"Processing failed: {stderr.decode(errors='ignore') if stderr else 'no stderr'}")

    except Exception as e:
        print(f"[{video_id}] ERROR: {e}")
        processing_status[video_id].update({
            "status": "error",
            "progress": 0,
            "message": f"Processing failed: {str(e)}"
        })
        save_processing_status()



@app.post("/api/download-all-zip")
async def download_all_as_zip(request: Request):
    """Download all completed files as a ZIP archive"""
    
    try:
        # Parse form data
        form = await request.form()
        video_ids = form.getlist('video_ids')
        
        # Filter only completed files
        completed_files = []
        for video_id in video_ids:
            if video_id in processing_status and processing_status[video_id].get("status") == "completed":
                output_path = processing_status[video_id].get("output_path")
                if output_path and Path(output_path).exists():
                    completed_files.append({
                        "video_id": video_id,
                        "filename": processing_status[video_id].get("filename", f"{video_id}.jpg"),
                        "path": output_path
                    })
        
        if not completed_files:
            raise HTTPException(status_code=404, detail="No completed files found")
        
        # Create temporary ZIP file
        temp_zip_path = Path(tempfile.mktemp(suffix=".zip"))
        
        with zipfile.ZipFile(temp_zip_path, 'w', zipfile.ZIP_DEFLATED) as zip_file:
            for file_info in completed_files:
                # Clean filename for ZIP
                safe_filename = "".join(c for c in file_info["filename"] if c.isalnum() or c in "._- ")
                if not safe_filename.lower().endswith(('.jpg', '.jpeg', '.mp4', '.png')):
                    safe_filename += ".jpg"
                
                # Add file to ZIP
                zip_file.write(file_info["path"], f"skyar_results/{safe_filename}")
        
        # Return ZIP file
        return FileResponse(
            path=temp_zip_path,
            filename=f"skyar_results_{int(time.time())}.zip",
            media_type="application/zip",
            background=None  # Don't delete the file automatically
        )
    
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to create ZIP: {str(e)}")


@app.post("/api/save-enhanced-image")
async def save_enhanced_image(request: Request):
    """Save an enhanced image with applied adjustments"""
    
    try:
        # Parse form data
        form = await request.form()
        video_id = form.get('video_id')
        image_data = form.get('image_data')  # Base64 encoded image
        
        if not video_id or not image_data:
            raise HTTPException(status_code=400, detail="Missing video_id or image_data")
        
        # Check if the original file exists in processing status
        if video_id not in processing_status:
            raise HTTPException(status_code=404, detail="Video ID not found")
        
        # Decode base64 image data
        try:
            # Remove data URL prefix if present
            if ',' in image_data:
                image_data = image_data.split(',')[1]
            
            # Decode base64
            image_bytes = base64.b64decode(image_data)
            
            # Get original file info
            original_info = processing_status[video_id]
            original_path = original_info.get("output_path")
            
            if not original_path or not Path(original_path).exists():
                raise HTTPException(status_code=404, detail="Original processed file not found")
            
            # Save enhanced image to the same path (overwrite)
            with open(original_path, 'wb') as f:
                f.write(image_bytes)
            
            # Update processing status
            processing_status[video_id]["enhanced"] = True
            processing_status[video_id]["last_enhanced"] = time.time()
            save_processing_status()
            
            return {"success": True, "message": "Enhanced image saved successfully"}
            
        except Exception as decode_error:
            raise HTTPException(status_code=400, detail=f"Failed to decode image data: {str(decode_error)}")
    
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save enhanced image: {str(e)}")


@app.post("/api/apply-preset-to-all")
async def apply_preset_to_all_images(request: Request):
    """Apply enhancement preset to all processed images"""
    
    try:
        # Parse form data
        form = await request.form()
        video_ids = form.getlist('video_ids')
        preset_name = form.get('preset_name')
        preset_settings = form.get('preset_settings')  # JSON string
        
        if not video_ids:
            raise HTTPException(status_code=400, detail="No video IDs provided")
        
        # This endpoint acknowledges the request but doesn't actually apply presets
        # since preset application happens on the frontend canvas
        # The frontend will need to apply presets and save each image individually
        
        return {
            "success": True, 
            "message": f"Preset application initiated for {len(video_ids)} images",
            "preset_name": preset_name,
            "count": len(video_ids)
        }
    
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to apply preset: {str(e)}")


async def process_batch_sequentially(batch_id: str, video_ids: List[str]):
    """Process videos in a batch one at a time to avoid resource contention"""
    print(f"Starting sequential batch processing for batch {batch_id} with {len(video_ids)} files")
    
    for i, video_id in enumerate(video_ids, 1):
        if video_id not in processing_status:
            print(f"Skipping {video_id} - not found in processing status")
            continue
            
        # Get stored processing request data
        request_data = processing_status[video_id].get("processing_request")
        if not request_data:
            print(f"Skipping {video_id} - no processing request data")
            continue
            
        print(f"Processing file {i}/{len(video_ids)}: {video_id}")
        
        # Create processing request object
        request = ProcessingRequest(
            video_id=video_id,
            sky_template=request_data["sky_template"],
            auto_light_matching=request_data["auto_light_matching"],
            relighting_factor=request_data["relighting_factor"],
            recoloring_factor=request_data["recoloring_factor"],
            halo_effect=request_data["halo_effect"]
        )
        
        # Update status to processing
        processing_status[video_id]["status"] = "processing"
        processing_status[video_id]["progress"] = 0
        processing_status[video_id]["message"] = f"Processing file {i}/{len(video_ids)} with {SKY_TEMPLATES[request_data['sky_template']]['name']} sky..."
        save_processing_status()
        
        # Process this video and wait for completion
        try:
            await run_skyar_processing(video_id, request)
            print(f"Successfully completed processing {video_id}")
        except Exception as e:
            print(f"Error processing {video_id}: {str(e)}")
            # Continue with next video even if this one fails
            processing_status[video_id]["status"] = "error"
            processing_status[video_id]["message"] = f"Processing failed: {str(e)}"
            save_processing_status()
    
    print(f"Batch processing completed for batch {batch_id}")


@app.get("/test-upload")
async def test_upload():
    """Test upload page"""
    from fastapi.responses import FileResponse
    return FileResponse("/app/test_upload.html")


@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {"status": "healthy", "service": "SkyAR Demo"}


async def process_batch_sequentially(batch_id: str, video_ids: List[str]):
    """Process videos in a batch one at a time"""
    for video_id in video_ids:
        if video_id not in processing_status:
            continue
            
        # Get stored processing request data
        request_data = processing_status[video_id].get("processing_request")
        if not request_data:
            continue
            
        # Create processing request object
        request = ProcessingRequest(
            video_id=video_id,
            sky_template=request_data["sky_template"],
            auto_light_matching=request_data["auto_light_matching"],
            relighting_factor=request_data["relighting_factor"],
            recoloring_factor=request_data["recoloring_factor"],
            halo_effect=request_data["halo_effect"]
        )
        
        # Update status to processing
        processing_status[video_id]["status"] = "processing"
        processing_status[video_id]["message"] = f"Processing with {SKY_TEMPLATES[request_data['sky_template']]['name']} sky..."
        save_processing_status()
        
        # Process this video
        try:
            await run_skyar_processing(video_id, request)
        except Exception as e:
            print(f"Error processing {video_id}: {str(e)}")
            # Continue with next video even if this one fails

@app.get("/api/skyboxes")
async def list_skyboxes():
    """Retourne la liste des images disponibles dans le dossier skybox"""
    skybox_dir = Path("./skybox")
    if not skybox_dir.exists():
        return {"success": False, "error": "Le dossier skybox est introuvable."}

    files = [
        f.name for f in skybox_dir.iterdir()
        if f.suffix.lower() in [".jpg", ".jpeg", ".png"]
    ]
    return {"success": True, "files": files}



if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8002)