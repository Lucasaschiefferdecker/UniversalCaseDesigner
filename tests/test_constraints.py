import pytest
from geometry.constraints import (validate_device_dimensions, clamp_corner_radius, clamp_image_scale, uniform_scale_factor, MIN_IMAGE_SCALE, MAX_IMAGE_SCALE)

def test_invalid_device_dimensions():
    for values in ((0,70,8),(-1,70,8),(150,0,8),(150,70,0)):
        with pytest.raises(ValueError):
            validate_device_dimensions(*values)

def test_corner_radius_is_limited():
    assert clamp_corner_radius(50,70,150) == 35

def test_image_scale_limits():
    assert clamp_image_scale(0) == MIN_IMAGE_SCALE
    assert clamp_image_scale(1000) == MAX_IMAGE_SCALE

def test_uniform_scale_uses_limiting_axis():
    assert uniform_scale_factor(2,1) == 1
