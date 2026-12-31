# SPDX-License-Identifier: GPL-3.0-or-later
"""Incremental, data-only shader and geometry graph synchronization.

Nodes are addressed by name, sockets by identifier, and edges by destination.
A rename is a deletion + creation. A color ramp or curve is one editing unit.
Interfaces and dependencies are handled separately by nodegroups.py.
Custom nodes, scripts and drivers are never transported.
No operators or file loads are used. Call on Blender's main thread only.
"""

import math

import bpy


# Only built-in shader nodes. Never instantiate an arbitrary registered type.
_TYPES = {"NodeFrame", "NodeReroute", "NodeGroupInput", "NodeGroupOutput"}
_TYPES.update("ShaderNode" + suffix for suffix in """
    AddShader AmbientOcclusion Attribute Background Bevel Blackbody BrightContrast
    BsdfAnisotropic BsdfDiffuse BsdfGlass BsdfHair BsdfHairPrincipled BsdfMetallic
    BsdfPrincipled BsdfRayPortal BsdfRefraction BsdfSheen BsdfToon BsdfTranslucent
    BsdfTransparent Bump CameraData Clamp CombineColor CombineHSV CombineRGB
    CombineXYZ Displacement EeveeSpecular Emission FloatCurve Fresnel Gamma Group
    HairInfo Holdout HueSaturation Invert LayerWeight LightFalloff LightPath
    LightInfo LightEvaluation LightAccumulation RadialTiling Raycast ShadowRaycast
    MapRange Mapping Math Mix MixRGB MixShader NewGeometry Normal NormalMap
    ObjectInfo OutputAOV OutputLight OutputLineStyle OutputMaterial OutputWorld
    ParticleInfo PointInfo RGB RGBCurve RGBToBW SeparateColor SeparateHSV
    SeparateRGB SeparateXYZ ShaderToRGB Squeeze SubsurfaceScattering Tangent
    TexBrick TexChecker TexCoord TexEnvironment TexGabor TexGradient TexImage
    TexMagic TexNoise TexSky TexVoronoi TexWave TexWhiteNoise UVAlongStroke
    UVMap ValToRGB Value VectorCurve VectorDisplacement VectorMath VectorRotate
    VectorTransform VertexColor VolumeAbsorption VolumeCoefficients VolumeInfo
    VolumePrincipled VolumeScatter Wavelength Wireframe
""".split())

# A data-only Geometry Nodes subset. Exclude custom nodes, importers, file
# paths, scripts, zones, bakes and nodes with dynamic item collections.
_GEOMETRY = {"NodeFrame", "NodeReroute", "NodeGroupInput", "NodeGroupOutput"}
_GEOMETRY.update("GeometryNode" + suffix for suffix in """
    AccumulateField AttributeDomainSize AttributeStatistic BlurAttribute BoundBox
    CollectionInfo ConvexHull CornersOfEdge CornersOfFace CornersOfVertex
    CurveArc CurveEndpointSelection CurveHandleTypeSelection CurveLength
    CurveOfPoint CurvePrimitiveBezierSegment CurvePrimitiveCircle CurvePrimitiveLine
    CurvePrimitiveQuadrilateral CurveQuadraticBezier CurveSetHandles CurveSpiral
    CurveSplineType CurveStar CurveToMesh CurveToPoints DeleteGeometry
    DistributePointsOnFaces DualMesh DuplicateElements EdgePathsToCurves
    EdgePathsToSelection EdgesOfCorner EdgesOfVertex EdgesToFaceGroups ExtrudeMesh
    FaceOfCorner FieldAtIndex FieldOnDomain FillCurve FilletCurve FlipFaces
    GeometryToInstance Group ImageInfo ImageTexture IndexOfNearest InputActiveCamera
    InputCollection InputCurveHandlePositions InputCurveTilt InputEdgeSmooth
    InputID InputImage InputIndex InputInstanceRotation InputInstanceScale
    InputMaterial InputMaterialIndex InputMeshEdgeAngle InputMeshEdgeNeighbors
    InputMeshEdgeVertices InputMeshFaceArea InputMeshFaceIsPlanar InputMeshFaceNeighbors
    InputMeshIsland InputMeshVertexNeighbors InputNamedAttribute InputNormal
    InputObject InputPosition InputRadius InputSceneTime InputShadeSmooth
    InputShortestEdgePaths InputSplineCyclic InputSplineResolution InputTangent
    InstanceOnPoints InstancesToPoints IsViewport JoinGeometry MaterialSelection
    MergeByDistance MeshBoolean MeshCircle MeshCone MeshCube MeshCylinder
    MeshFaceSetBoundaries MeshGrid MeshIcoSphere MeshLine MeshToCurve MeshToPoints
    MeshUVSphere ObjectInfo OffsetCornerInFace OffsetPointInCurve Points PointsOfCurve
    PointsToCurves PointsToVertices Proximity Raycast RealizeInstances RemoveAttribute
    RenameAttribute ReplaceMaterial ResampleCurve ReverseCurve RotateInstances
    SampleCurve SampleIndex SampleNearest SampleNearestSurface SampleUVSurface
    ScaleElements ScaleInstances SelfObject SeparateComponents SeparateGeometry
    SetCurveHandlePositions SetCurveNormal SetCurveRadius SetCurveTilt SetID
    SetMaterial SetMaterialIndex SetPointRadius SetPosition SetShadeSmooth
    SetSplineCyclic SetSplineResolution SortElements SplineLength SplineParameter
    SplitEdges SplitToInstances StoreNamedAttribute SubdivideCurve SubdivideMesh
    SubdivisionSurface Switch Transform TranslateInstances Triangulate TrimCurve
    UVPackIslands UVUnwrap VertexOfCorner
""".split())
_GEOMETRY.update("FunctionNode" + suffix for suffix in """
    AlignEulerToVector AlignRotationToVector AxisAngleToRotation BooleanMath
    CombineMatrix CombineTransform Compare EulerToRotation FloatToInt InputBool
    InputColor InputInt InputRotation InputVector IntegerMath InvertMatrix
    InvertRotation MatrixMultiply ProjectPoint QuaternionToRotation RandomValue
    RotateEuler RotateRotation RotateVector RotationToAxisAngle RotationToEuler
    RotationToQuaternion SeparateMatrix SeparateTransform TransformDirection
    TransformPoint TransposeMatrix
""".split())
_GEOMETRY.update("ShaderNode" + suffix for suffix in """
    Blackbody Clamp CombineXYZ FloatCurve MapRange
    Math Mix MixRGB RGBCurve SeparateXYZ TexBrick TexChecker
    TexGabor TexGradient TexMagic TexNoise TexVoronoi TexWave TexWhiteNoise ValToRGB
    Value VectorCurve VectorMath VectorRotate
""".split())
_GROUP_NODES = {"ShaderNodeGroup", "GeometryNodeGroup", "CompositorNodeGroup", "NodeGroupInput", "NodeGroupOutput"}
_SOCKET_REFS = {"MATERIAL": "materials", "OBJECT": "objects", "COLLECTION": "collections",
                "IMAGE": "images"}


def _sid(socket):
    # Blender assigns different Socket_N IDs to the same interface when it
    # was built in a different order. Group sockets use directional positions.
    if socket.node.bl_idname in _GROUP_NODES and socket.bl_idname != "NodeSocketVirtual":
        slots = socket.node.outputs if socket.is_output else socket.node.inputs
        return "@" + str(next(i for i, item in enumerate(slots) if item == socket))
    return socket.identifier


def _default(socket):
    value = socket.default_value
    if socket.type in _SOCKET_REFS:
        return value.name if value else ""
    return _value(value)


def _set_default(socket, value):
    if socket.type in _SOCKET_REFS:
        if isinstance(value, str) and "\x00" not in value:
            ref = getattr(bpy.data, _SOCKET_REFS[socket.type]).get(value) if value else None
            if (ref or not value) and socket.default_value != ref:
                socket.default_value = ref
    elif socket.type in _DEFAULTS:
        _set(socket, "default_value", value)


_MATERIAL = """
    diffuse_color metallic roughness specular_intensity specular_color
    surface_render_method displacement_method use_transparency_overlap
    use_backface_culling use_backface_culling_shadow use_transparent_shadow
    use_raytrace_refraction thickness_mode use_thickness_from_shadow
    volume_intersection_method max_vertex_displacement pass_index
""".split()

# Grease Pencil material settings are separate from the shader graph.
_INK = """
    color fill_color mix_color mix_factor mix_stroke_factor texture_angle
    texture_scale texture_offset pixel_size hide ghost texture_clamp flip
    use_overlap_strokes use_stroke_holdout use_fill_holdout show_stroke show_fill
    alignment_mode alignment_rotation mode stroke_style fill_style gradient_type
""".split()

# Attribute names come exclusively from this list, never the network.
_PROPS = """
    label location width hide mute use_custom_color color show_options show_preview
    shrink label_size samples inside only_local attribute_type attribute_name
    distribution component model parametrization fresnel_type subsurface_method
    invert clamp_type mode space clamp interpolation_type data_type vector_type
    operation use_clamp factor_mode blend_type clamp_factor clamp_result use_alpha
    uv_map aov_name target is_active_output falloff direction_type axis
    offset_frequency squash_frequency offset squash from_instancer projection
    interpolation gabor_type gradient_type projection_blend extension
    turbulence_depth noise_dimensions noise_type normalize sky_type sun_direction
    turbidity ground_albedo sun_disc sun_size sun_intensity sun_elevation sun_rotation
    altitude air_density dust_density ozone_density voronoi_dimensions distance
    feature wave_type bands_direction rings_direction wave_profile use_tips
    rotation_type convert_from convert_to layer_name phase use_pixel_size
    input_type domain transform_space solver fill_type count_mode spline_type
    handle_type mapping mapping_mode mapping_type boundary_smooth uv_smooth pivot_axis
    target_element interpolation_type rounding_mode rotation_space transform_mode
    quad_method ngon_method component_type data_type_target domain_size
    boolean integer vector vector_dimensions geometries_mode node_axis rotation
""".split()
_REFS = {"image": "images", "object": "objects", "node_tree": "node_groups",
         "material": "materials", "collection": "collections"}
_DEFAULTS = {"VALUE", "RGBA", "VECTOR", "INT", "BOOLEAN", "ROTATION", "STRING", "MENU"}
_IMAGE_USER = ("use_auto_refresh", "use_cyclic", "frame_duration", "frame_offset", "frame_start", "tile")
_CURVE = "tone extend use_clip clip_min_x clip_min_y clip_max_x clip_max_y black_level white_level".split()
_RAMP = ("color_mode", "hue_interpolation", "interpolation")
_NODE_PROPS = {}


def _properties(node):
    kind = node.bl_idname
    if kind not in _NODE_PROPS:
        props = tuple(k for k in dict.fromkeys(_PROPS) if k in node.bl_rna.properties
                      and not node.bl_rna.properties[k].is_readonly
                      and node.bl_rna.properties[k].type not in ("POINTER", "COLLECTION"))
        _NODE_PROPS[kind] = props + ("height",) if kind == "NodeFrame" else props
    return _NODE_PROPS[kind]


def _value(value):
    if isinstance(value, float):
        return value if math.isfinite(value) else 0.0
    if isinstance(value, (str, int)):
        return value
    return [_value(x) for x in value]


def _set(owner, attr, value):
    if isinstance(value, str) and "\x00" in value:
        return
    if _value(getattr(owner, attr)) != value:
        try:
            setattr(owner, attr, value)
        except (ValueError, TypeError, OverflowError):
            # For example, a newer version's enum value or group socket type.
            pass


def _prefix(name):
    # A length prefix prevents ambiguity even for node names containing '/'.
    return f"{len(name)}:{name}/"


def _ramp(ramp):
    return [[e.position, list(e.color)] for e in ramp.elements]


def _curves(mapping):
    return [[[p.location.x, p.location.y, p.handle_type] for p in curve.points]
            for curve in mapping.curves]


def _number(x):
    return isinstance(x, (float, int)) and -3.4e38 <= x <= 3.4e38


def _valid_stops(stops):
    return (isinstance(stops, list) and 1 <= len(stops) <= 32
            and all(isinstance(s, list) and len(s) == 2 and _number(s[0])
                    and isinstance(s[1], list) and len(s[1]) == 4 and all(map(_number, s[1]))
                    for s in stops))


def _valid_points(points):
    return (isinstance(points, list) and 2 <= len(points) <= 1024
            and all(isinstance(p, list) and len(p) == 3 and _number(p[0]) and _number(p[1])
                    and p[2] in ("AUTO", "AUTO_CLAMPED", "VECTOR") for p in points))


def capture_tree(tree):
    """Return a flat, JSON-compatible state for a node tree."""
    allowed = _GEOMETRY if tree.type == "GEOMETRY" else _TYPES
    state = {"geometry_tree" if tree.type == "GEOMETRY" else "shader_tree": 1}
    for node in tree.nodes:
        if node.bl_idname not in allowed:
            continue
        state["node/" + node.name] = node.bl_idname
        prefix = _prefix(node.name)
        state[prefix + "parent"] = node.parent.name if node.parent else ""
        for attr in _properties(node):
            state[prefix + attr] = _value(getattr(node, attr))
        for attr in _REFS:
            if attr in node.bl_rna.properties and node.bl_rna.properties[attr].type == "POINTER":
                ref = getattr(node, attr)
                state[prefix + attr] = ref.name if ref else ""
        if hasattr(node, "image_user"):
            for attr in _IMAGE_USER:
                state[prefix + attr] = getattr(node.image_user, attr)
        if node.bl_idname != "NodeReroute":
            for key, sockets in (("i/", node.inputs), ("o/", node.outputs)):
                for socket in sockets:
                    if ((socket.type in _DEFAULTS or socket.type in _SOCKET_REFS)
                            and hasattr(socket, "default_value")):
                        state[prefix + key + _sid(socket)] = _default(socket)
        if hasattr(node, "color_ramp"):
            for attr in _RAMP:
                state[prefix + attr] = getattr(node.color_ramp, attr)
            state[prefix + "ramp"] = _ramp(node.color_ramp)
        if isinstance(getattr(node, "mapping", None), bpy.types.CurveMapping):
            for attr in _CURVE:
                state[prefix + attr] = _value(getattr(node.mapping, attr))
            state[prefix + "curves"] = _curves(node.mapping)

    multi = {}
    for link in tree.links:
        if link.from_node.bl_idname in allowed and link.to_node.bl_idname in allowed:
            key = _prefix(link.to_node.name) + "link/" + _sid(link.to_socket)
            spec = [link.from_node.name, _sid(link.from_socket), link.is_muted]
            if link.to_socket.is_multi_input:
                multi.setdefault(key, []).append((link.multi_input_sort_id, spec))
            else:
                state[key] = spec
    for key, entries in multi.items():
        state[key] = [spec for _, spec in sorted(entries)]
    return state


def capture(material):
    """Capture material settings and its active graph."""
    use_nodes = bpy.app.version >= (5, 0, 0) or material.use_nodes
    state = {"use_nodes": use_nodes}
    ink = material.grease_pencil
    if ink:
        for key in _INK:
            if hasattr(ink, key):
                state["ink:" + key] = _value(getattr(ink, key))
    for attr in _MATERIAL:
        if hasattr(material, attr):
            state[attr] = _value(getattr(material, attr))
    if use_nodes and material.node_tree:
        state.update(capture_tree(material.node_tree))
    return state


def _apply_special(node, state, prefix):
    if hasattr(node, "color_ramp"):
        ramp = node.color_ramp
        for attr in _RAMP:
            if prefix + attr in state:
                _set(ramp, attr, state[prefix + attr])
        stops = state.get(prefix + "ramp")
        if _valid_stops(stops) and _ramp(ramp) != stops:
            # Blender reorders the collection as positions change.
            while len(ramp.elements) > 1:
                ramp.elements.remove(ramp.elements[-1])
            ramp.elements[0].position = stops[0][0]
            for position, _ in stops[1:]:
                ramp.elements.new(position)
            # Stops may share a position, so set colors after the final sort.
            for element, (_, color) in zip(ramp.elements, stops):
                element.color = color

    if isinstance(getattr(node, "mapping", None), bpy.types.CurveMapping):
        mapping = node.mapping
        for attr in _CURVE:
            if prefix + attr in state:
                _set(mapping, attr, state[prefix + attr])
        curves = state.get(prefix + "curves")
        if isinstance(curves, list) and _curves(mapping) != curves:
            for curve, points in zip(mapping.curves, curves):
                if not _valid_points(points):
                    continue
                while len(curve.points) > 2:
                    curve.points.remove(curve.points[1])
                for i in (0, -1):
                    x, y, handle = points[i]
                    curve.points[i].location = (x, y)
                    curve.points[i].handle_type = handle
                for x, y, handle in points[1:-1]:
                    curve.points.new(x, y).handle_type = handle
            mapping.update()


def _apply_node(node, nodes, state):
    prefix = _prefix(node.name)
    name = state.get(prefix + "parent", "")
    parent = nodes.get(name) if isinstance(name, str) else None
    if parent and (parent.bl_idname != "NodeFrame" or parent == node):
        parent = None
    ancestor = parent
    while ancestor:
        if ancestor == node:
            parent = None
            break
        ancestor = ancestor.parent
    if node.parent != parent:
        node.parent = parent

    # Group assignment can replace socket collections. Do it before resolving
    # either defaults or links, and reject recursive group references.
    for attr, collection in _REFS.items():
        key = prefix + attr
        prop = node.bl_rna.properties.get(attr)
        if not isinstance(state.get(key), str) or not prop or prop.type != "POINTER" or prop.is_readonly:
            continue
        ref = getattr(bpy.data, collection).get(state[key])
        if state[key] and not ref:
            continue
        if attr == "node_tree" and ref:
            if ref.type != node.id_data.type or ref == node.id_data or ref.contains_tree(node.id_data):
                continue
        if getattr(node, attr) != ref:
            setattr(node, attr, ref)
    if hasattr(node, "image_user"):
        for attr in _IMAGE_USER:
            if prefix + attr in state:
                _set(node.image_user, attr, state[prefix + attr])
    for attr in _properties(node):
        if prefix + attr in state:
            _set(node, attr, state[prefix + attr])
    if node.bl_idname != "NodeReroute":
        for key, sockets in (("i/", node.inputs), ("o/", node.outputs)):
            for socket in sockets:
                field = prefix + key + _sid(socket)
                if field in state and hasattr(socket, "default_value"):
                    _set_default(socket, state[field])
    _apply_special(node, state, prefix)


def _apply_links(tree, nodes, state):
    existing = {}
    for link in tree.links:
        if link.from_node.name in nodes and link.to_node.name in nodes:
            existing[(link.to_node.name, _sid(link.to_socket))] = link

    for name, node in nodes.items():
        prefix = _prefix(name) + "link/"
        for socket in node.inputs:
            if socket.bl_idname == "NodeSocketVirtual":
                continue  # Linking a virtual socket alters the group interface.
            sid = _sid(socket)
            link = existing.get((name, sid))
            spec = state.get(prefix + sid)
            if socket.is_multi_input:
                _apply_multi(tree, nodes, socket, spec or [])
                continue
            if not spec:
                if link:
                    tree.links.remove(link)
                continue
            if not isinstance(spec, list) or len(spec) != 3:
                continue
            src, identifier, muted = spec
            if not isinstance(src, str) or src not in nodes or src == name or not isinstance(muted, bool):
                continue
            out = next((s for s in nodes[src].outputs if _sid(s) == identifier), None)
            if not out or out.bl_idname == "NodeSocketVirtual":
                continue
            if not link or link.from_socket != out:
                link = tree.links.new(out, socket)
            if link and link.is_muted != muted:
                link.is_muted = muted


def _apply_multi(tree, nodes, socket, entries):
    # Blender adds multi-input links in increasing sort order. A scene can
    # depend on this order, e.g. Join Geometry before an Index field.
    current = sorted(socket.links, key=lambda link: link.multi_input_sort_id)
    if [[l.from_node.name, _sid(l.from_socket), l.is_muted] for l in current] == entries:
        return
    if not isinstance(entries, list) or len(entries) > 1024:
        raise ValueError("Invalid multi-input links")
    wanted = []
    for spec in entries:
        if not isinstance(spec, list) or len(spec) != 3:
            raise ValueError("Invalid graph connection")
        src, sid, muted = spec
        if not isinstance(src, str) or src not in nodes or type(muted) is not bool:
            raise ValueError("Invalid graph connection")
        source = next((s for s in nodes[src].outputs if _sid(s) == sid), None)
        if not source or source.bl_idname == "NodeSocketVirtual":
            raise ValueError("Missing source socket")
        wanted.append((source, muted))
    for link in current:
        tree.links.remove(link)
    for source, muted in wanted:
        tree.links.new(source, socket).is_muted = muted


def apply_tree(tree, state):
    """Apply a complete merged state without rebuilding unchanged nodes."""
    if tree.type == "GEOMETRY" and state.get("geometry_tree") == 1:
        allowed = _GEOMETRY
    elif tree.type == "SHADER" and state.get("shader_tree") == 1:
        allowed = _TYPES
    else:
        return
    if not tree.is_editable:
        return
    wanted = {k[5:]: v for k, v in state.items() if k.startswith("node/")}
    limit = bpy.types.Node.bl_rna.properties["name"].length_max
    for node in list(tree.nodes):
        kind = wanted.get(node.name)
        if node.name in wanted and (not isinstance(kind, str) or kind not in allowed):
            continue
        if node.bl_idname in allowed and kind != node.bl_idname:
            tree.nodes.remove(node)
    nodes = {}
    for name, kind in wanted.items():
        if not isinstance(kind, str) or kind not in allowed or not name or "\x00" in name:
            continue
        if limit and len(name.encode("utf-8")) >= limit:
            continue
        node = tree.nodes.get(name)
        if not node:
            try:
                node = tree.nodes.new(kind)
            except RuntimeError:
                continue  # Not registered in this Blender version.
            node.name = name
            node.select = False
        if node.bl_idname == kind:
            nodes[name] = node
    # Detach first so swapping nested frames works in either network order.
    for node in nodes.values():
        if node.parent and node.parent.name != state.get(_prefix(node.name) + "parent"):
            node.parent = None
    for node in nodes.values():
        _apply_node(node, nodes, state)
    _apply_links(tree, nodes, state)


def apply(material, state):
    """Apply a complete merged material state, keeping local selection."""
    if not material.is_editable:
        return
    if "ink:color" in state:
        if not material.grease_pencil:
            if material.users:
                raise ValueError("Grease Pencil material name already in use")
            bpy.data.materials.create_gpencil_data(material)
        for key in _INK:
            if "ink:" + key in state and hasattr(material.grease_pencil, key):
                _set(material.grease_pencil, key, state["ink:" + key])
    if bpy.app.version < (5, 0, 0) and "use_nodes" in state:
        _set(material, "use_nodes", state["use_nodes"])
    for attr in _MATERIAL:
        if attr in state and hasattr(material, attr):
            _set(material, attr, state[attr])
    if material.node_tree:
        apply_tree(material.node_tree, state)
