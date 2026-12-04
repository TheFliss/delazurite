import argparse
import time
import os
import sys
import json
import shlex

import pyjson5
from concurrent.futures import ProcessPoolExecutor

from delazurite import util
import delazurite.project.project
from delazurite.material import Material
from delazurite.material.stage import ShaderStage
from delazurite.material.platform import ShaderPlatform
from delazurite.material.encryption import EncryptionType
from delazurite.compiler.macro_define import MacroDefine
from delazurite.material.shader_pass import Pass
from delazurite.material.shader_pass.variant import Variant
from delazurite.material.shader_pass.shader_definition import ShaderDefinition
from delazurite.decompiler.dxil_decompiler import DxilSpirv, SpirvCross
from delazurite.decompiler.macro_decompiler.macro_decompiler import (
    InputVariant,
    restore_code,
)


def list_packed_materials(args) -> list[str]:
    material_files = []
    if len(args.inputs) == 0:
        raise Exception("Material path argument was expected")

    for material_path in args.inputs:
        if not os.path.exists(material_path):
            raise Exception("Invalid path to material or folder")

        if os.path.isfile(material_path):
            material_files.append(material_path)
        else:
            for entry in os.listdir(material_path):
                entry: str
                file_path = os.path.join(material_path, entry)
                if os.path.isfile(file_path) and file_path.endswith(Material.EXTENSION):
                    material_files.append(file_path)

    return material_files


def list_unpacked_materials(args):
    material_folders = []
    for path in args.inputs:
        if not os.path.exists(path):
            raise Exception("Invalid path to material or folder")

        if os.path.isfile(path) and os.path.basename(path) == "material.json":
            material_folders.append(os.path.dirname(path))
        elif os.path.isdir(path) and os.path.isfile(
            os.path.join(path, "material.json")
        ):
            material_folders.append(path)
        elif os.path.isdir(path):
            for child_path in os.listdir(path):
                child_path = os.path.join(path, child_path)
                if os.path.isdir(child_path) and os.path.isfile(
                    os.path.join(child_path, "material.json")
                ):
                    material_folders.append(child_path)

    return material_folders


def _split_tool_args(value: str) -> list[str]:
    """
    Splits a string of additional decompiler arguments using shell-like rules
    (quotes are respected). Arguments starting with a dash must be passed in
    a single quoted string after the equals sign, for example:

    --spirv-cross-args="--shader-model 62 --hlsl-16-bit-types"
    """
    return shlex.split(value)


def unpack(args):
    if args.output != "" and not os.path.exists(args.output):
        os.makedirs(args.output)

    dxil_spirv = None
    spirv_cross = None
    if args.decompile_dxil:
        if args.skip_shaders:
            print(
                "Warning! --skip-shaders argument was provided, "
                "so shaders cannot be decompiled."
            )
        else:
            # Raises an exception with a clear message if tools are not found.
            dxil_spirv = DxilSpirv(args.dxil_spirv)
            spirv_cross = SpirvCross(args.spirv_cross)

    for file in list_packed_materials(args):
        file_name: str = os.path.basename(file)
        print(file_name)

        material = Material.load_bin_file(file, args.platforms_to_skip)
        if args.sort_flags:
            material.sort_variants()

        # That should keep the project protected legally.
        skip_shaders = args.skip_shaders
        if material.encryption != EncryptionType.NONE and not args.decrypt_for_personal_use:
            print(
                f"Warning! {material.name} material is encrypted. "
                "This tool cannot be used to obtain decrypted shaders."
            )
            skip_shaders = True

        material.store(
            file_name.removesuffix(Material.EXTENSION), args.output, skip_shaders, args.clear
        )

        if args.decompile_dxil and not skip_shaders:
            material_name = file_name.removesuffix(Material.EXTENSION)
            material_dir = os.path.abspath(os.path.join(args.output, material_name))

            decompiled = material.decompile_dxil(
                dxil_spirv,
                spirv_cross,
                _split_tool_args(args.spirv_cross_args),
                backend=args.decompile_backend,
                dxil_spirv_args=_split_tool_args(args.dxil_spirv_args),
                progress=lambda line: print("  " + line),
            )
            for shader_pass, variant_index, shader in decompiled:
                _store_decompiled_shader(
                    shader_pass, variant_index, shader, material_dir, args.decompile_backend
                )
            print(f"Decompiled {len(decompiled)} shaders via dxil-spirv and spirv-cross")


def _store_decompiled_shader(
    shader_pass: Pass, variant_index: int, shader, material_dir: str, backend: str = "bgfx"
):
    """
    Stores decompiled HLSL/GLSL source code of a single shader into
    "<material_dir>/passes/<pass_name>/<index>.<platform>.<stage>.decompiled.<ext>".
    """
    extension = "hlsl" if backend == "dxc" else "glsl"

    file_name = shader.get_shader_file_name(variant_index)
    file_name = file_name.removesuffix(
        "." + shader.platform.file_extension()
    ) + f".decompiled.{extension}"

    folder_path = os.path.join(material_dir, "passes", shader_pass.name)
    with open(os.path.join(folder_path, file_name), "wb") as f:
        f.write(shader.bgfx_shader.shader_bytes)


def pack(args):
    if args.output != "" and not os.path.exists(args.output):
        os.makedirs(args.output)

    for file in list_unpacked_materials(args):
        file_name: str = os.path.basename(os.path.abspath(file)) + Material.EXTENSION
        print(file_name)

        material = Material()
        material.load_unpacked_material(file)

        with open(os.path.join(args.output, file_name), "wb") as f:
            material.write(f)


def label(args):
    if args.output != "" and not os.path.exists(args.output):
        os.makedirs(args.output)

    for file in list_packed_materials(args):
        file_name: str = os.path.basename(file)
        print(file_name)

        material = Material.load_bin_file(file)
        material.label()
        with open(os.path.join(args.output, file_name), "wb") as f:
            material.write(f)


def clear(args):
    if args.output != "" and not os.path.exists(args.output):
        os.makedirs(args.output)

    for file in list_packed_materials(args):
        file_name: str = os.path.basename(file)
        print(file_name)

        material = Material.load_bin_file(file)

        for shader_pass in material.passes:
            for variant in shader_pass.variants:
                for shader in variant.shaders:
                    shader.bgfx_shader.shader_bytes = bytes()

        material.encryption = EncryptionType.NONE
        with open(os.path.join(args.output, file_name), "wb") as f:
            material.write(f)


def restore_single_material(args, file: str):
    file_name: str = os.path.basename(file)
    print(file_name)
    file_name = file_name.removesuffix(Material.EXTENSION)
    material = Material.load_bin_file(file)

    material.passes.sort(key=lambda x: x.name)
    material.sort_variants()
    varying = material.restore_varying_def(args.timeout)
    if varying:
        with open(os.path.join(args.output, file_name + ".varying.def.sc"), "w") as f:
            f.write(varying)
    else:
        print(
            "Failed to generate varying.def.sc file, no input/output definitions were found in the target material."
        )

    # That should keep the project safe legally.
    if material.encryption != EncryptionType.NONE:
        print(
            f"Warning! {file_name} material is encrypted. "
            "This tool cannot be used to restore decrypted shaders."
        )
        return

    shader_codes = material.restore_shaders(
        {ShaderPlatform.ESSL_310},
        set(ShaderStage),
        args.split_passes,
        args.merge_stages,
        not args.no_processing,
        args.timeout,
        progress=lambda line: print("  " + line),
    )
    for platform, stage, shader_pass, code in shader_codes:
        file_name_tokens = [file_name]
        if args.split_passes:
            file_name_tokens.append(shader_pass)
        file_name_tokens.append(platform.name)
        if not args.merge_stages:
            file_name_tokens.append(stage.name)
        file_name_tokens.append(
            platform.file_extension() if args.no_processing else "sc"
        )
        with open(
            os.path.join(args.output, ".".join(file_name_tokens)),
            "w",
        ) as f:
            f.write(code)


def restore(args):
    if args.output != "" and not os.path.exists(args.output):
        os.makedirs(args.output)

    paths = list_packed_materials(args)

    # Roughly sort tasks by complexity (estimated from file size).
    paths = list(zip(paths, (os.path.getsize(p) for p in paths)))
    paths.sort(key=lambda f: f[1], reverse=True)
    paths = [p[0] for p in paths]

    with ProcessPoolExecutor(max_workers=args.max_workers or None) as executor:
        # Normally, workers will not raise any exceptions during execution
        # but iterating over results will raise them properly.
        for _ in executor.map(restore_single_material, [args] * len(paths), paths):
            pass


def build(args):
    if args.output != "" and not os.path.exists(args.output):
        os.makedirs(args.output)

    defines = [MacroDefine.from_string(d) for d in args.defines]
    for path in args.inputs:
        print(f'Compiling project "{path}"')
        delazurite.project.project.compile(
            path,
            args.profile,
            args.output,
            args.materials,
            args.exclude,
            defines,
            args.shaderc,
            args.dxc,
            args.shaderc_args,
            args.dxc_args,
            args.max_workers or None,
            not args.skip_validation,
            args.glslang,
        )


def _format_info(obj: list | dict, depth=0) -> str:
    INDENT = "  "
    SEPARATOR = INDENT + "- "
    txt = "\n" if depth and obj else ""
    if isinstance(obj, list):
        txt += "\n".join(
            (SEPARATOR if depth else "") + _format_info(val, depth + 1) for val in obj
        )
        if obj and depth > 1:
            txt = INDENT + txt.replace("\n", "\n" + INDENT)
    elif isinstance(obj, dict):
        txt += "\n".join(
            (SEPARATOR if depth else "")
            + str(key)
            + (f" ({len(val)})" if isinstance(val, list) else "")
            + ": "
            + _format_info(val, depth + 1)
            for key, val in obj.items()
        )
        if obj and depth > 1:
            txt = INDENT + txt.replace("\n", "\n" + INDENT)
    else:
        return str(obj)

    return txt


def info(args):
    for file in list_packed_materials(args):
        file_name: str = os.path.basename(file)
        material = Material.load_bin_file(file)

        shader_count = 0
        for shader_pass in material.passes:
            for variant in shader_pass.variants:
                shader_count += len(variant.shaders)

        material.buffers.sort(key=lambda x: x.register_slot)
        material.sort_variants()
        material.passes.sort(key=lambda x: x.name)
        material.uniforms.sort(key=lambda x: x.name)

        platforms = [p.name for p in material.get_platforms()]
        platforms.sort()
        stages = [p.name for p in material.get_stages()]
        stages.sort()

        passes_object = {}
        output_bindings_object = {}
        for shader_pass in material.passes:
            macro = util.generate_pass_name_macro(shader_pass.name)

            reconstruction = util.reconstruct_fragment_outputs(
                shader_pass.output_binding_signature
            )

            if reconstruction is None:
                fragment_outputs = "Unknown"
            else:
                reconstruction.sort()
                fragment_outputs = ", ".join(reconstruction)
                fragment_outputs = f"[{fragment_outputs}]"
            fragment_outputs = f"{fragment_outputs} (Signature = {shader_pass.output_binding_signature})"
            passes_object[shader_pass.name] = macro
            output_bindings_object[shader_pass.name] = fragment_outputs

        info = {
            "Name": material.name,
            "Format Version": material.version,
            "Encryption": material.encryption.name,
            "Parent": material.parent,
            "Total Shaders": shader_count,
            "Platforms": platforms,
            "Stages": stages,
            "Passes": passes_object,
            "Fragment Output Bindings": output_bindings_object,
            "Flags": {
                key: {v: util.generate_flag_name_macro(key, v) for v in value}
                for key, value in material.get_flag_definitions().items()
            },
            "Buffers": {
                f"{b.precision.name} {b.type.name} {b.name}{' '+ b.texture_format if b.texture_format else ''}": {
                    "Register Slot": b.register_slot,
                    "Binding Slot": b.binding_slot,
                    "Slot Count": b.slot_count,
                    "Unordered Access": b.unordered_access,
                    "Texture Path": b.texture_path,
                    "Sampler State": (
                        {
                            "Texture Filter": b.sampler_state.filter.name,
                            "Texture Wrap": b.sampler_state.wrapping.name,
                        }
                        if b.sampler_state
                        else ""
                    ),
                    "Custom Type Info": (
                        {
                            "Struct": b.custom_type_info.struct,
                            "Size": b.custom_type_info.size,
                        }
                        if b.custom_type_info
                        else ""
                    ),
                }
                for b in material.buffers
            },
            "Uniforms": [
                f"{u.type.name} {u.name}{'['+str(u.count)+']' if u.count > 1 else ''}{(' = [' + ', '.join(str(d) for d in u.default)+']') if u.default else ''}"
                for u in material.uniforms
            ],
            "Uniform Overrides": sorted(
                [
                    f"{key}: {value}"
                    for key, value in material.uniform_overrides.items()
                ],
            ),
        }
        print(f"#### {file_name} ####")
        print(_format_info(info))


def serialize(args):
    for file in list_packed_materials(args):
        file_name: str = os.path.basename(file).removesuffix(Material.EXTENSION)
        print(file_name)

        material = Material.load_bin_file(file)

        material.buffers.sort(key=lambda x: x.name)
        material.uniforms.sort(key=lambda x: x.name)
        material.passes.sort(key=lambda x: x.name)
        material.sort_variants()

        material.store_minimal(file_name, args.output)


def convert(args):
    for file in list_packed_materials(args):
        file_name: str = os.path.basename(file)
        print(file_name)

        material = Material.load_bin_file(file)
        material.version = args.version

        with open(os.path.join(args.output, file_name), "wb") as f:
            material.write(f)

def create_project(args):
    project_path = args.project_path

    if not os.path.exists(project_path):
        os.makedirs(project_path)
    elif not os.path.isdir(project_path):
        raise Exception(f'"{project_path}" is not a folder')

    project_config_path = os.path.join(project_path, "project.json")
    if os.path.exists(project_config_path) and not args.force:
        raise Exception(
            f'Project config "{project_config_path}" already exists, '
            "use --force to overwrite it"
        )

    config_temp = {
        "base_profile": {
            "platforms": args.platforms,
            "merge_source": args.merge_source,
            "include_patterns": [],
        }
    }

    with open(project_config_path, "w", encoding="utf-8") as json_file:
        json.dump(config_temp, json_file, indent=2)

    print(f'Created project at "{os.path.abspath(project_path)}"')
    print(
        f'Use "delazurite create-material -P {project_path} MATERIAL_NAME" '
        "to add materials to the project"
    )


def _get_default_platforms():
    return [ShaderPlatform.ESSL_310, ShaderPlatform.Direct3D_SM65]


def _get_project_platforms(project_path: str) -> list[ShaderPlatform]:
    """
    Reads target platforms from the base profile of the project config.
    Falls back to default platforms if the config is missing or empty.
    """
    config_path = os.path.join(project_path, "project.json")
    if os.path.isfile(config_path):
        try:
            with open(config_path) as f:
                json_data = pyjson5.load(f)
            platforms = json_data.get("base_profile", {}).get("platforms", [])
            if platforms:
                return [ShaderPlatform[name] for name in platforms]
        except Exception as e:
            print(f'Warning! Failed to read project config "{config_path}": {e}')

    return _get_default_platforms()


def _write_template_sources(mat_dir: str, supported_platforms: list[str] | None = None):
    """
    Writes per-material compiler config and template shader source files.
    """
    config = {
        "compiler": {"type": "shaderc", "options": []},
        "file_overwrite": {
            "default": {
                "fragment": "shaders/fragment.sc",
                "vertex": "shaders/vertex.sc",
                "varying": "shaders/varying.def.sc",
            }
        },
    }
    if supported_platforms is not None:
        config["supported_platforms"] = supported_platforms

    with open(os.path.join(mat_dir, "config.json"), "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)

    shaders_dir = os.path.join(mat_dir, "shaders")
    os.makedirs(shaders_dir, exist_ok=True)

    with open(os.path.join(shaders_dir, "vertex.sc"), "w") as f:
        f.write(
            "// TODO: This is a minimal template vertex shader. Write your own code here.\n"
            "//\n"
            "// Vertex attributes, varyings and fragment outputs are declared in\n"
            "// the shaders/varying.def.sc file, and referenced with $input / $output.\n"
            "// Attributes are prefixed with \"a_\", varyings with \"v_\".\n"
            "\n"
            "$input a_position\n"
            "$output v_color0\n"
            "\n"
            "void main() {\n"
            "    gl_Position = vec4(a_position, 1.0);\n"
            "    v_color0 = vec4(1.0, 1.0, 1.0, 1.0);\n"
            "}\n"
        )

    with open(os.path.join(shaders_dir, "fragment.sc"), "w") as f:
        f.write(
            "// TODO: This is a minimal template fragment shader. Write your own code here.\n"
            "//\n"
            "// Varyings and fragment outputs are declared in the\n"
            "// shaders/varying.def.sc file, and referenced with $input / $output.\n"
            "\n"
            "$input v_color0\n"
            "\n"
            "void main() {\n"
            "    gl_FragColor = v_color0;\n"
            "}\n"
        )

    with open(os.path.join(shaders_dir, "varying.def.sc"), "w") as f:
        f.write(
            "// Declares vertex attributes, varyings and fragment outputs.\n"
            "// Format: [<precision>] [<interpolation>] <type> <name> : <semantic>;\n"
            "//\n"
            "// Vertex attributes are referenced with the \"a_\" prefix,\n"
            "// varyings with the \"v_\" prefix inside shader code.\n"
            "//\n"
            "// Examples of additional declarations:\n"
            "// vec2 a_texcoord0 : TEXCOORD0;\n"
            "// vec4 a_color0 : COLOR0;\n"
            "// lowp vec3 v_normal : NORMAL;\n"
            "\n"
            "vec3 a_position : POSITION;\n"
            "vec4 v_color0 : COLOR0;\n"
        )


def _register_materials(project_path: str, names: list[str]):
    """
    Adds material folders to the include patterns of the project base profile,
    so that they are picked up by the build command.
    """
    config_path = os.path.join(project_path, "project.json")
    if not os.path.isfile(config_path):
        print(
            f'Warning! Project config "{config_path}" was not found. '
            "Materials were not registered in the project, they will not be "
            "compiled unless added to include_patterns manually.\n"
            'Hint: create a project with the "create" command first.'
        )
        return

    with open(config_path) as f:
        json_data = pyjson5.load(f)

    base_profile = json_data.setdefault("base_profile", {})
    include_patterns = base_profile.setdefault("include_patterns", [])

    updated = False
    for name in names:
        if name not in include_patterns:
            include_patterns.append(name)
            updated = True

    if updated:
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(json_data, f, indent=2)


def _add_empty_material(project_path: str, name: str, platforms: list[ShaderPlatform]):
    """
    Creates a material folder with an empty template for creating a shader
    from scratch: material.json, a template pass with shader definitions for
    each target platform, compiler config and shader source stubs.
    """
    mat_dir = os.path.join(project_path, name)
    if os.path.exists(mat_dir):
        raise Exception(f'Material folder "{mat_dir}" already exists')

    material = Material()
    material.version = Material.LATEST_VERSION
    material.name = name

    shader_pass = Pass()
    shader_pass.name = "Opaque"

    variant = Variant()
    variant.is_supported = True
    for platform in platforms:
        for stage in (ShaderStage.Vertex, ShaderStage.Fragment):
            shader = ShaderDefinition()
            shader.stage = stage
            shader.platform = platform
            variant.shaders.append(shader)
    shader_pass.variants = [variant]
    material.passes = [shader_pass]

    # Stores material.json, passes/Opaque/pass.json and empty shader stubs,
    # which are required for the folder to be recognized as a material.
    material.store(name, project_path)

    _write_template_sources(mat_dir)
    print(f'Created empty material "{name}"')


def _add_material_from_bin(args, project_path: str) -> str:
    """
    Adds a material to the project, based on a compiled .material.bin file.
    The full material structure is stored inside the project folder, so the
    project remains self-contained. With the --decompile flag, DXIL shaders
    are additionally decompiled into readable BGFX SC source files via
    dxil-spirv and spirv-cross.
    """
    name = args.inputs[0] if args.inputs else ""

    material = Material.load_bin_file(args.from_bin)
    if not name:
        name = material.name or os.path.basename(args.from_bin).removesuffix(
            Material.EXTENSION
        )
    if not name:
        raise Exception(
            "Failed to determine the material name, please specify it explicitly"
        )

    mat_dir = os.path.join(project_path, name)
    if os.path.exists(mat_dir):
        if args.clear:
            util.clear_dir(mat_dir)
        else:
            raise Exception(
                f'Material folder "{mat_dir}" already exists, use --clear to overwrite it'
            )

    # Stores the full material structure: material.json, buffers, uniforms and
    # passes with variants and compiled shaders.
    store_started = time.perf_counter()
    material.store(name, project_path)
    variant_count = sum(len(shader_pass.variants) for shader_pass in material.passes)
    shader_count = sum(
        len(variant.shaders) for shader_pass in material.passes for variant in shader_pass.variants
    )
    print(
        f"[1/3] Stored material structure "
        f"({len(material.passes)} passes, {variant_count} variants, "
        f"{shader_count} shaders) in {time.perf_counter() - store_started:.2f}s"
    )

    if not args.decompile:
        _write_template_sources(mat_dir)
        print(f'Added material "{name}"')
        return name

    # That should keep the project protected legally.
    if material.encryption != EncryptionType.NONE and not args.decrypt_for_personal_use:
        print(
            f"Warning! {material.name} material is encrypted. "
            "This tool cannot be used to obtain decompiled shader sources."
        )
        return name

    # Target platforms for decompilation: DXIL-based Direct3D platforms
    # present in the material (Direct3D SM 6.x). SM 6.5 is preferred.
    dxil_platforms = {
        platform
        for platform in material.get_platforms()
        if platform.name.startswith("Direct3D_SM6")
    }
    if not dxil_platforms:
        print(
            "Warning! Material does not have any Direct3D SM 6.x shaders, "
            "there is nothing to decompile."
        )
        return name

    if args.decompile_platforms:
        platforms = {ShaderPlatform[name] for name in args.decompile_platforms}
    elif ShaderPlatform.Direct3D_SM65 in dxil_platforms:
        platforms = {ShaderPlatform.Direct3D_SM65}
    else:
        platforms = dxil_platforms

    try:
        # Raises an exception with a clear message if tools are not found.
        dxil_spirv = DxilSpirv(args.dxil_spirv)
        spirv_cross = SpirvCross(args.spirv_cross)
    except Exception as e:
        print(f"Warning! {e}\nSkipping decompilation.")
        return name

    target_shader_count = sum(
        1
        for shader_pass in material.passes
        for variant in shader_pass.variants
        for shader in variant.shaders
        if shader.platform in platforms
    )
    print(
        f"[2/3] Decompiling DXIL shaders "
        f"({', '.join(sorted(p.name for p in platforms))}, "
        f"{target_shader_count} shaders, {args.decompile_backend} backend)..."
    )
    decompile_started = time.perf_counter()
    decompiled = material.decompile_dxil(
        dxil_spirv,
        spirv_cross,
        _split_tool_args(args.spirv_cross_args),
        platforms,
        args.decompile_backend,
        dxil_spirv_args=_split_tool_args(args.dxil_spirv_args),
        progress=lambda line: print("  " + line),
    )
    print(
        f"      Decompiled {len(decompiled)} shaders in "
        f"{time.perf_counter() - decompile_started:.2f}s"
    )

    material_dir = os.path.abspath(mat_dir)
    for shader_pass, variant_index, shader in decompiled:
        _store_decompiled_shader(shader_pass, variant_index, shader, material_dir, args.decompile_backend)

    print("[3/3] Restoring shader sources...")
    restore_started = time.perf_counter()
    if args.restore:
        if args.decompile_backend == "dxc":
            _restore_hlsl_sources(material, material_dir, platforms, args)
        else:
            _restore_bgfx_sources(material, material_dir, platforms, args)
    else:
        _restore_variant_sources(material, material_dir, platforms, args)
    print(f"      Done in {time.perf_counter() - restore_started:.2f}s")

    print(f'Added material "{name}" with decompiled shader sources')
    return name


def _has_code(code: str) -> bool:
    """
    Checks whether restored shader code contains anything besides the header
    comment. Restore produces only a comment header if none of the variants
    of the stage were successfully restored.
    """
    stripped = code.lstrip()
    if stripped.startswith("/*"):
        end = stripped.find("*/")
        if end != -1:
            stripped = stripped[end + 2 :].strip()
    return bool(stripped)


def _restore_hlsl_sources(material: Material, material_dir: str, platforms, args):
    """
    Restores per-pass HLSL source files from decompiled DXIL shaders
    (DXC backend). Compiled with the DXC compiler during project build.
    """
    shader_codes = material.restore_shaders(
        platforms,
        set(ShaderStage),
        split_passes=True,
        merge_stages=False,
        process_shaders=False,
        search_timeout=args.timeout,
        progress=lambda line: print("  " + line),
    )

    stage_files = {
        ShaderStage.Fragment: "fragment.hlsl",
        ShaderStage.Vertex: "vertex.hlsl",
        ShaderStage.Compute: "compute.hlsl",
        ShaderStage.Unknown: "unknown.hlsl",
    }

    file_overwrite = {"default": {"entry_point": "main"}, "passes": {}}
    for _, stage, shader_pass, code in shader_codes:
        # Restore may produce empty code if none of the variants of this stage
        # were successfully decompiled.
        if not _has_code(code):
            print(
                f'Warning! No HLSL code was restored for pass "{shader_pass}" '
                f"({stage.name}), vanilla compiled shaders will be kept for this stage."
            )
            continue

        relative_path = os.path.join("shaders", shader_pass, stage_files[stage])
        file_path = os.path.join(material_dir, relative_path)
        os.makedirs(os.path.dirname(file_path), exist_ok=True)

        with open(file_path, "w") as f:
            f.write(code)

        pass_overwrite = file_overwrite["passes"].setdefault(shader_pass, {})
        stage_key = stage_files[stage].removesuffix(".hlsl")
        pass_overwrite[stage_key] = relative_path.replace(os.sep, "/")

    config = {
        "compiler": {"type": "dxc", "options": []},
        # Only decompiled platforms are compiled from source files, remaining
        # platforms use vanilla compiled shaders stored in the passes folder.
        "supported_platforms": sorted(platform.name for platform in platforms),
        "file_overwrite": file_overwrite,
    }
    with open(os.path.join(material_dir, "config.json"), "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)


def _restore_bgfx_sources(material: Material, material_dir: str, platforms, args):
    """
    Restores per-pass BGFX SC source files from decompiled DXIL shaders
    (BGFX backend), together with a varying.def.sc file. Compiled with the
    SHADERC compiler during project build.
    """
    # Restores a varying.def.sc file for all material platforms.
    shaders_dir = os.path.join(material_dir, "shaders")
    os.makedirs(shaders_dir, exist_ok=True)

    varying = material.restore_varying_def(args.timeout)
    if varying:
        if not varying.endswith("\n"):
            varying += "\n"
        with open(os.path.join(shaders_dir, "varying.def.sc"), "w") as f:
            f.write(varying)
    else:
        print(
            "Warning! Failed to generate varying.def.sc file, "
            "no input/output definitions were found in the target material."
        )

    # Restores per-pass BGFX SC source files from decompiled code.
    shader_codes = material.restore_shaders(
        platforms,
        set(ShaderStage),
        split_passes=True,
        merge_stages=False,
        process_shaders=True,
        search_timeout=args.timeout,
        progress=lambda line: print("  " + line),
    )

    stage_files = {
        ShaderStage.Fragment: "fragment.sc",
        ShaderStage.Vertex: "vertex.sc",
        ShaderStage.Compute: "compute.sc",
        ShaderStage.Unknown: "unknown.sc",
    }

    file_overwrite = {"default": {"varying": "shaders/varying.def.sc"}, "passes": {}}
    for _, stage, shader_pass, code in shader_codes:
        # Restore may produce empty code if none of the variants of this stage
        # were successfully decompiled.
        if not _has_code(code):
            print(
                f'Warning! No BGFX SC code was restored for pass "{shader_pass}" '
                f"({stage.name}), vanilla compiled shaders will be kept for this stage."
            )
            continue

        relative_path = os.path.join("shaders", shader_pass, stage_files[stage])
        file_path = os.path.join(material_dir, relative_path)
        os.makedirs(os.path.dirname(file_path), exist_ok=True)

        with open(file_path, "w") as f:
            f.write(code)

        pass_overwrite = file_overwrite["passes"].setdefault(shader_pass, {})
        stage_key = stage_files[stage].removesuffix(".sc")
        pass_overwrite[stage_key] = relative_path.replace(os.sep, "/")

    config = {
        "compiler": {"type": "shaderc", "options": []},
        # Restored BGFX SC sources are compiled for the non-Direct3D platforms
        # (ESSL, GLSL, etc.) that are enabled in the project. Direct3D
        # platforms keep vanilla compiled shaders stored in the passes folder,
        # as compiling them from BGFX SC requires the DXC toolchain.
        "supported_platforms": sorted(
            platform.name
            for platform in set(ShaderPlatform)
            if not platform.name.startswith("Direct3D")
        ),
        "file_overwrite": file_overwrite,
    }
    with open(os.path.join(material_dir, "config.json"), "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)


STAGE_FILE_KEYS = {
    ShaderStage.Fragment: "fragment",
    ShaderStage.Vertex: "vertex",
    ShaderStage.Compute: "compute",
    ShaderStage.Unknown: "unknown",
}


def _restore_variant_sources(material: Material, material_dir: str, platforms, args):
    """
    Restores a separate source file for every shader variant from decompiled
    DXIL shaders and generates config.json, which maps each variant to its
    own file. Passes with a single variant get plain per-stage file entries
    (old config format), passes with multiple variants get a "variants"
    section, so old configs keep working with the new patch.
    """
    backend = args.decompile_backend
    process_shaders = backend == "bgfx"
    extension = "hlsl" if backend == "dxc" else "sc"

    shaders_dir = os.path.join(material_dir, "shaders")
    os.makedirs(shaders_dir, exist_ok=True)

    if process_shaders:
        varying = material.restore_varying_def(args.timeout)
        if varying:
            if not varying.endswith("\n"):
                varying += "\n"
            with open(os.path.join(shaders_dir, "varying.def.sc"), "w") as f:
                f.write(varying)
        else:
            print(
                "Warning! Failed to generate varying.def.sc file, "
                "no input/output definitions were found in the target material."
            )

    # Collects decompiled shader code per pass, variant and stage. Variants
    # and stages without decompiled code are not referenced in the config,
    # so they keep vanilla compiled shaders on build.
    decompiled: dict[tuple[str, int], dict[ShaderStage, dict[str, str]]] = {}
    variant_flags: dict[tuple[str, int], dict[str, str]] = {}
    variant_counts: dict[str, int] = {}

    for shader_pass in material.passes:
        variant_counts[shader_pass.name] = len(shader_pass.variants)
        for variant_index, variant in enumerate(shader_pass.variants):
            for shader in variant.shaders:
                if shader.platform not in platforms:
                    continue

                try:
                    code = shader.bgfx_shader.shader_bytes.decode()
                except UnicodeDecodeError:
                    continue

                key = (shader_pass.name, variant_index)
                stage_codes = decompiled.setdefault(key, {})
                stage_codes.setdefault(shader.stage, {})[shader.platform.name] = code
                variant_flags[key] = variant.flags

    file_overwrite_passes: dict[str, dict] = {}
    restored_count = 0
    multi_platform = len(platforms) > 1

    for pass_index, shader_pass in enumerate(material.passes):
        pass_name = shader_pass.name
        pass_entries: dict[int, dict] = {}

        for variant_index in range(variant_counts[pass_name]):
            stage_codes = decompiled.get((pass_name, variant_index), {})
            if not stage_codes:
                continue

            variant_started = time.perf_counter()
            variant_files = 0
            flags = variant_flags.get((pass_name, variant_index), {})
            variant_entry: dict = {}

            for stage in sorted(stage_codes, key=lambda x: x.name):
                stage_key = STAGE_FILE_KEYS[stage]
                platform_codes = stage_codes[stage]

                for platform_name, code in platform_codes.items():
                    input_flags = {("f_" + k): v for k, v in flags.items()}
                    _, restored_code = restore_code(
                        [InputVariant(input_flags, code)],
                        process_shaders=process_shaders,
                        search_timeout=args.timeout,
                    )

                    comment_data: dict[str, list[str]] = {
                        "Pass": [pass_name],
                        "Variant": [
                            f"#{variant_index}"
                            + (
                                ": "
                                + ", ".join(
                                    f"{k}={v}" for k, v in sorted(flags.items())
                                )
                                if flags
                                else ""
                            )
                        ],
                    }
                    if material.buffers:
                        buffers = material.buffers.copy()
                        buffers.sort(key=lambda b: b.name)
                        comment_data["Buffers"] = [
                            b.format_to_glsl() for b in buffers
                        ]
                    if material.uniforms:
                        uniforms = material.uniforms.copy()
                        uniforms.sort(key=lambda u: u.name)
                        comment_data["Uniforms"] = [
                            u.format_to_glsl() for u in uniforms
                        ]

                    restored_code = util.insert_header_comment(
                        restored_code,
                        util.generate_shader_header_comment(comment_data),
                    )

                    # Passes with a single variant and materials with a single
                    # decompiled platform get clean file names, everything
                    # else gets an index (and platform) prefix.
                    file_name = ""
                    if variant_counts[pass_name] > 1:
                        file_name += f"{variant_index}."
                    if multi_platform:
                        file_name += f"{platform_name}."
                    file_name += f"{stage_key}.{extension}"

                    relative_path = os.path.join("shaders", pass_name, file_name)
                    file_path = os.path.join(material_dir, relative_path)
                    os.makedirs(os.path.dirname(file_path), exist_ok=True)

                    with open(file_path, "w") as f:
                        f.write(restored_code)

                    restored_count += 1
                    variant_files += 1
                    relative_path = relative_path.replace(os.sep, "/")

                    if multi_platform:
                        variant_entry.setdefault("platforms", {}).setdefault(
                            platform_name, {}
                        )[stage_key] = relative_path
                    else:
                        variant_entry[stage_key] = relative_path

            if variant_entry:
                pass_entries[variant_index] = variant_entry
                print(
                    f"  [{pass_index + 1}/{len(material.passes)}] \"{pass_name}\" "
                    f"variant #{variant_index}: {variant_files} file(s) in "
                    f"{time.perf_counter() - variant_started:.2f}s"
                )

        if not pass_entries:
            continue

        if variant_counts[pass_name] == 1:
            # There is no point in a variants section for a single variant,
            # plain per-stage entries are used instead (old config format).
            file_overwrite_passes[pass_name] = pass_entries[0]
        else:
            file_overwrite_passes[pass_name] = {
                "variants": {
                    str(index): pass_entries[index]
                    for index in sorted(pass_entries)
                }
            }

    if backend == "dxc":
        default_overwrite = {"entry_point": "main"}
        # Only decompiled platforms are compiled from source files, remaining
        # platforms use vanilla compiled shaders stored in the passes folder.
        supported_platforms = sorted(platform.name for platform in platforms)
    else:
        default_overwrite = {"varying": "shaders/varying.def.sc"}
        # Restored BGFX SC sources are compiled for the non-Direct3D platforms
        # (ESSL, GLSL, etc.) that are enabled in the project.
        supported_platforms = sorted(
            platform.name
            for platform in set(ShaderPlatform)
            if not platform.name.startswith("Direct3D")
        )

    config = {
        "compiler": {"type": "dxc" if backend == "dxc" else "shaderc", "options": []},
        "supported_platforms": supported_platforms,
        "file_overwrite": {
            "default": default_overwrite,
            "passes": file_overwrite_passes,
        },
    }
    with open(os.path.join(material_dir, "config.json"), "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)

    print(
        f"Restored {restored_count} per-variant shader sources "
        "into the shaders folder"
    )

def create_material(args):
    project_path = args.project_path
    if not os.path.isdir(project_path):
        raise Exception(f'The project path "{project_path}" does not exist')

    names: list[str] = list(args.inputs)
    if args.from_bin:
        if len(names) > 1:
            raise Exception(
                "Only one material name can be specified when using --from-bin"
            )
        name = _add_material_from_bin(args, project_path)
        names = [name]
    else:
        if args.restore:
            print(
                "Warning! --restore has no effect without --from-bin --decompile, "
                "there is nothing to restore."
            )
        if not names:
            raise Exception("Material name argument was expected")
        platforms = _get_project_platforms(project_path)
        for name in names:
            _add_empty_material(project_path, name, platforms)

    _register_materials(project_path, names)

class HelpOnErrorParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_help()
        print(f"\nError: {message}\n", file=sys.stderr)
        sys.exit(2)

def main():
    parser = HelpOnErrorParser(
        description="Unofficial shader development tool and reverse engineering for Minecraft: Bedrock Edition with RenderDragon graphics engine",
        epilog="For more information, see documentation at https://veka0.github.io/lazurite/",
    )

    commands = {
        "unpack": unpack,
        "pack": pack,
        "label": label,
        "restore": restore,
        "build": build,
        "info": info,
        "clear": clear,
        "serialize": serialize,
        "convert": convert,
        "create": create_project,
        "create-material": create_material,
    }

    # Common arguments.
    parent_parser = argparse.ArgumentParser(add_help=False)
    parent_parser.add_argument("inputs", nargs="+", help="List of inputs")
    parent_parser.add_argument("-o", "--output", type=str, default="", help="Output path")

    subparsers = parser.add_subparsers(dest="command", required=True, help="Command to use")

    # Unpack arguments.
    group = subparsers.add_parser("unpack", parents=[parent_parser], help="Unpack .material.bin files")
    group.add_argument(
        "--sort-flags",
        action="store_true",
        help="Sorts variants and flags alphabeticaly during unpacking",
    )
    group.add_argument(
        "--skip-shaders",
        action="store_true",
        help="Don't unpack compiled shaders"
    )
    group.add_argument(
        "--platforms-to-skip",
        type=str,
        nargs="*",
        default=[],
        help="Don't unpack platform-specific compiled shaders"
    )
    group.add_argument(
        "--clear",
        action="store_true",
        help="Delete an existing output directory"
    )
    group.add_argument(
        "--decrypt-for-personal-use",
        action="store_true",
        help="Don't use if materials are encrypted"
    )
    group.add_argument(
        "-d",
        "--decompile-dxil",
        action="store_true",
        help="Decompile DXIL shaders (Direct3D SM 6.x) into readable source code via dxil-spirv and spirv-cross",
    )
    group.add_argument(
        "--decompile-backend",
        type=str,
        choices=("dxc", "bgfx"),
        default="dxc",
        help=(
            "Decompilation backend: "
            '"dxc" produces HLSL sources (for the DXC compiler), '
            '"bgfx" produces GLSL sources (for the BGFX/SHADERC compiler)'
        ),
    )
    group.add_argument(
        "--dxil-spirv", type=str, default=None, help="dxil-spirv decompiler command"
    )
    group.add_argument(
        "--dxil-spirv-args",
        type=str,
        default="",
        help=(
            'Additional dxil-spirv arguments, e.g. --dxil-spirv-args="--use-reflection-names". '
            "Arguments starting with a dash must be passed in a single quoted string "
            "after the equals sign"
        ),
    )
    group.add_argument(
        "--spirv-cross", type=str, default=None, help="spirv-cross decompiler command"
    )
    group.add_argument(
        "--spirv-cross-args",
        type=str,
        default="",
        help=(
            'Additional spirv-cross arguments, e.g. --spirv-cross-args="--shader-model 62". '
            "Arguments starting with a dash must be passed in a single quoted string "
            "after the equals sign"
        ),
    )

    # Pack arguments.
    group = subparsers.add_parser("pack", parents=[parent_parser], help="Pack the unpacked .material.bin")

    # Label arguments.
    group = subparsers.add_parser("label", parents=[parent_parser], help="Add a comment with debug information to plain text shaders")

    # Restore arguments.
    group = subparsers.add_parser("restore", parents=[parent_parser], help="Try to restore the shader code from .material.bin")
    group.add_argument(
        "--max-workers",
        type=int,
        default=0,
        help="Maximum numbers of cores or processes to use during restore or build commands",
    )
    group.add_argument(
        "--no-processing",
        action="store_true",
        help="Disable additional processing used for converting from restored GLSL to BGFX SC",
    )
    group.add_argument(
        "--timeout",
        type=float,
        default=10,
        help="Maximum time allowed for slow search restoring algorithm, in seconds",
    )
    group.add_argument(
        "--split-passes",
        action="store_true",
        help="Restore separate files for individual passes",
    )
    group.add_argument(
        "--merge-stages",
        action="store_true",
        help="Restore shader stages in a single file",
    )
    # Not implemented.
    # cli_parser.add_argument("--stages", default=["all"], nargs="*")
    # cli_parser.add_argument("--platforms", default=["essl_310"], nargs="*")

    # Build arguments.
    group = subparsers.add_parser("build", parents=[parent_parser], help="Build the project")
    group.add_argument(
        "-p",
        "--profile",
        type=str,
        nargs="*",
        help="Profiles to use when building projects",
    )
    group.add_argument(
        "-m",
        "--materials",
        type=str,
        nargs="*",
        default=[],
        help="Glob patterns for choosing materials during project compilation.",
    )
    group.add_argument(
        "-e",
        "--exclude",
        type=str,
        nargs="*",
        default=[],
        help="Glob patterns for excluding materials during project compilation.",
    )
    group.add_argument(
        "-d",
        "--defines",
        type=str,
        nargs="*",
        default=[],
        help="Additional defines, passed to shader compiler",
    )
    group.add_argument(
        "--max-workers",
        type=int,
        default=0,
        help="Maximum numbers of cores or processes to use during restore or build commands",
    )
    group.add_argument(
        "--shaderc", type=str, default=None, help="SHADERC compiler command"
    )
    group.add_argument("--dxc", type=str, default=None, help="DXC compiler command")
    group.add_argument(
        "--shaderc-args",
        type=str,
        nargs="*",
        default=[],
        help="Additional SHADERC compiler arguments",
    )
    group.add_argument(
        "--dxc-args",
        type=str,
        nargs="*",
        default=[],
        help="Additional DXC compiler arguments",
    )
    group.add_argument(
        "--skip-validation",
        action="store_true",
        help="Do not validate compiled GLSL and ESSL code.",
    )
    group.add_argument(
        "--glslang", type=str, default=None, help="glslang validator command"
    )

    # Info arguments.
    group = subparsers.add_parser("info", parents=[parent_parser], help="Display useful information about input materials")

    # Clear arguments.
    group = subparsers.add_parser("clear", parents=[parent_parser], help="Clear compiled shaders in materials, while removing encryption")

    # Serialize arguments.
    group = subparsers.add_parser("serialize", parents=[parent_parser], help="Generate minimal .material.json files that can be used as merge source")

    # Convert arguments
    group = subparsers.add_parser("convert", parents=[parent_parser], help="Convert between .material.bin file format versions")
    group.add_argument(
        "-v",
        "--version",
        type=int,
        default=Material.LATEST_VERSION,
        help="Output material format version",
    )

    # Create project arguments.
    group = subparsers.add_parser("create", help="Create a shader project")
    group.add_argument(
        "-P",
        "--project-path",
        type=str,
        required=True,
        help="Path to the project folder to create",
    )
    group.add_argument(
        "--platforms",
        type=str,
        nargs="*",
        default=["ESSL_310", "Direct3D_SM65"],
        help="Target platforms of the project (default: ESSL_310 Direct3D_SM65)",
    )
    group.add_argument(
        "--merge-source",
        type=str,
        nargs="*",
        default=[],
        help="Paths to vanilla materials or folders with materials, used for merging",
    )
    group.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing project.json",
    )

    # Create project materials arguments.
    group = subparsers.add_parser("create-material", help="Add a material to an existing project")
    group.add_argument(
        "-P",
        "--project-path",
        type=str,
        required=True,
        help="Path to the existing project folder",
    )
    group.add_argument(
        "inputs",
        nargs="*",
        help="Material names (folder names inside the project)",
    )
    group.add_argument(
        "--from-bin",
        type=str,
        default=None,
        help="Populate the material from a compiled .material.bin file",
    )
    group.add_argument(
        "-d",
        "--decompile",
        action="store_true",
        help=(
            "With --from-bin: decompile DXIL shaders (Direct3D SM 6.x) into "
            "readable source files (one file per variant) in the shaders folder "
            "and generate config.json, so the decompiled shaders are compiled "
            "on build. Use -r/--restore to merge variants into single files "
            "with macro conditionals instead"
        ),
    )
    group.add_argument(
        "-r",
        "--restore",
        action="store_true",
        help=(
            "With --decompile: restore merged shader sources (one file per "
            "pass and stage, variants combined into macro conditionals) "
            "instead of per-variant files. Not always needed: per-variant "
            "files are compiled correctly without it"
        ),
    )
    group.add_argument(
        "--decompile-backend",
        type=str,
        choices=("dxc", "bgfx"),
        default="dxc",
        help=(
            "With --decompile: decompilation backend. "
            '"dxc" produces HLSL sources, compiled with the DXC compiler '
            '(default), "bgfx" produces BGFX SC sources, compiled with SHADERC'
        ),
    )
    group.add_argument(
        "--decompile-platforms",
        type=str,
        nargs="*",
        default=[],
        help="Platforms to decompile (default: Direct3D_SM65 if present)",
    )
    group.add_argument(
        "--dxil-spirv", type=str, default=None, help="dxil-spirv decompiler command"
    )
    group.add_argument(
        "--dxil-spirv-args",
        type=str,
        default="",
        help=(
            'Additional dxil-spirv arguments, e.g. --dxil-spirv-args="--use-reflection-names". '
            "Arguments starting with a dash must be passed in a single quoted string "
            "after the equals sign"
        ),
    )
    group.add_argument(
        "--spirv-cross", type=str, default=None, help="spirv-cross decompiler command"
    )
    group.add_argument(
        "--spirv-cross-args",
        type=str,
        default="",
        help=(
            'Additional spirv-cross arguments, e.g. --spirv-cross-args="--shader-model 62". '
            "Arguments starting with a dash must be passed in a single quoted string "
            "after the equals sign"
        ),
    )
    group.add_argument(
        "--timeout",
        type=float,
        default=10,
        help="Maximum time allowed for slow search restoring algorithm, in seconds",
    )
    group.add_argument(
        "--clear",
        action="store_true",
        help="Overwrite an existing material folder",
    )
    group.add_argument(
        "--decrypt-for-personal-use",
        action="store_true",
        help="Don't use if materials are encrypted",
    )

    # Execute command.
    args = parser.parse_args()
    current_time = time.perf_counter()

    commands[args.command](args)

    print(f"Completed in {round(time.perf_counter() - current_time, 2)} seconds")
