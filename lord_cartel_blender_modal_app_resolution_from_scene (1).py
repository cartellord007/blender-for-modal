import subprocess
import zipfile
from pathlib import Path
import modal

volume = modal.Volume.from_name("blender-panorama-files", create_if_missing=True)
BLENDER_URL = "https://ftp.nluug.nl/pub/graphics/blender/release/Blender5.1/blender-5.1.0-linux-x64.tar.xz"
image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("curl", "xz-utils", "unzip", "libsm6", "libxext6", "libxrender1", "libxi6", "libxkbcommon0", "libxxf86vm1", "libgl1", "libegl1", "libglx0")
    .run_commands(
        f"curl -L --fail --retry 3 -o /tmp/blender.tar.xz '{BLENDER_URL}' "
        "&& mkdir -p /opt/blender && tar -xf /tmp/blender.tar.xz -C /opt/blender && rm /tmp/blender.tar.xz"
    )
)
app = modal.App("lord-cartel-blender-render")

@app.function(image=image, gpu="A10", timeout=4 * 60 * 60, volumes={"/data": volume})
def render_blend(frame: int = 45, samples: int = 500, output_format: str = "PNG"):
    import shutil
    data_dir = Path("/data")
    zip_file = data_dir / "project.zip"
    project_dir = Path("/tmp/blender-project")
    output_dir = data_dir / "renders"
    blender = "/opt/blender/blender-5.1.0-linux-x64/blender"
    if not zip_file.exists():
        raise FileNotFoundError("Upload your ZIP to /project.zip in the blender-panorama-files Volume first.")
    if samples < 1:
        raise ValueError("Samples must be at least 1.")
    if output_format not in {"PNG", "JPEG", "OPEN_EXR"}:
        raise ValueError("Format must be PNG, JPEG, or OPEN_EXR.")
    if project_dir.exists():
        shutil.rmtree(project_dir)
    project_dir.mkdir(parents=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    print("Extracting project ZIP...")
    with zipfile.ZipFile(zip_file) as archive:
        root = project_dir.resolve()
        for member in archive.infolist():
            if not (project_dir / member.filename).resolve().is_relative_to(root):
                raise ValueError(f"Unsafe ZIP path: {member.filename}")
        archive.extractall(project_dir)
    blend_file = next(project_dir.rglob("*.blend"), None)
    if blend_file is None:
        raise FileNotFoundError("No .blend file found inside the ZIP.")
    print(f"Using scene: {blend_file}")
    gpu_script = '''
import bpy
prefs = bpy.context.preferences
cprefs = prefs.addons["cycles"].preferences
cprefs.compute_device_type = "CUDA"
cprefs.get_devices()
gpus = []
for device in cprefs.devices:
    device.use = device.type == "CUDA"
    print("Cycles device:", device.name, device.type, "enabled:", device.use)
    if device.type == "CUDA" and device.use:
        gpus.append(device)
if not gpus:
    raise RuntimeError("No CUDA GPU detected by Blender Cycles.")
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.cycles.device = "GPU"
scene.cycles.use_denoising = True
scene.cycles.denoiser = 'OPTIX'
print("Cycles CUDA GPU rendering enabled.")
'''
    settings_script = f'''
import bpy
scene = bpy.context.scene
scene.frame_set({int(frame)})
# Preserve resolution and percentage stored in the Blender scene.
scene.cycles.samples = {int(samples)}
scene.render.image_settings.file_format = "{output_format}"
scene.render.filepath = "/data/renders/panorama"
print("Frame", scene.frame_current, "resolution from scene:", scene.render.resolution_x, "x", scene.render.resolution_y, "percentage", scene.render.resolution_percentage, "samples", scene.cycles.samples)
'''
    Path("/tmp/enable_cycles_cuda.py").write_text(gpu_script)
    Path("/tmp/render_settings.py").write_text(settings_script)
    subprocess.run(["nvidia-smi"], check=True)
    subprocess.run([blender, str(blend_file), "-b", "-P", "/tmp/enable_cycles_cuda.py",
                    "-P", "/tmp/render_settings.py", "-o", str(output_dir / "panorama"), "-f", str(frame)], check=True)
    volume.commit()
    print("Render complete. Files:")
    for item in sorted(output_dir.iterdir()):
        print(item.name, f"({item.stat().st_size:,} bytes)")

@app.local_entrypoint()
def main(frame: int = 45, samples: int = 128, format: str = "PNG"):
    render_blend.remote(frame=frame, samples=samples, output_format=format.upper())
