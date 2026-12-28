"""Conversão entre cena (pixels/unidades Qt) e coordenadas CAD em mm."""


def scene_to_device_mm(project, x_scene, y_scene, origin_scene=(0.0, 0.0), face=None):
    ox, oy = origin_scene
    return (
        project.pixel_to_mm(float(x_scene) - float(ox), face),
        project.pixel_to_mm(float(y_scene) - float(oy), face),
    )


def device_mm_to_scene(project, x_mm, y_mm, origin_scene=(0.0, 0.0), face=None):
    ox, oy = origin_scene
    return (
        float(ox) + project.mm_to_pixel(float(x_mm), face),
        float(oy) + project.mm_to_pixel(float(y_mm), face),
    )
