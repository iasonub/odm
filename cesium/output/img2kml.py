'''
基于 try-kml.py 修改版本：直接使用 EXIF 数据生成 KML，
坐标计算与 try-kml.py 完全一致，在 KML 的 <Data> 元素中
嵌入云台偏航角 (GimbalYawDegree)，供 Cesium 等前端读取后
自动纠正图片方向，无需旋转图片或生成额外文件。
'''

from math import cos, sin, pi, tan, isfinite
from pathlib import Path

D2R = pi / 180


def im_to_ground(xp, yp, pitch, roll, yaw, x_cam=0, y_cam=0, h_cam=0, fp=900):
    '''
    xp, yp: 以图像中心为原点的图上坐标（像素）
    xp → 图像右侧, yp ↑ 图像上侧
    所有角度单位为度
    '''
    alpha = -pitch * D2R
    beta = -yaw * D2R
    gamma = roll * D2R
    f = fp
    x_im = xp
    y_im = yp
    z_cam = h_cam

    denom = f * cos(gamma) * sin(alpha) - y_im * cos(alpha) + x_im * sin(alpha) * sin(gamma)

    x = -(
        x_cam * y_im * cos(alpha) - f * x_cam * cos(gamma) * sin(alpha)
        + f * z_cam * cos(beta) * sin(gamma) - x_im * z_cam * cos(beta) * cos(gamma)
        + y_im * z_cam * sin(alpha) * sin(beta) - x_cam * x_im * sin(alpha) * sin(gamma)
        + f * z_cam * cos(alpha) * cos(gamma) * sin(beta)
        + x_im * z_cam * cos(alpha) * sin(beta) * sin(gamma)
    ) / denom

    y = (
        x_im * y_cam * sin(alpha) * sin(gamma) - y_cam * y_im * cos(alpha)
        + f * y_cam * cos(gamma) * sin(alpha) + y_im * z_cam * cos(beta) * sin(alpha)
        - f * z_cam * sin(beta) * sin(gamma) + x_im * z_cam * cos(gamma) * sin(beta)
        + f * z_cam * cos(alpha) * cos(beta) * cos(gamma)
        + x_im * z_cam * cos(alpha) * cos(beta) * sin(gamma)
    ) / denom

    return x, y


def im_to_ground_checked(xp, yp, pitch, roll, yaw, x_cam=0, y_cam=0, h_cam=0, fp=900, eps=1e-12):
    """Return None for non-finite inputs, a non-positive height or horizon ray."""
    if not all(isfinite(v) for v in (xp, yp, pitch, roll, yaw, x_cam, y_cam, h_cam, fp)):
        return None
    alpha, gamma = -pitch * D2R, roll * D2R
    denom = fp * cos(gamma) * sin(alpha) - yp * cos(alpha) + xp * sin(alpha) * sin(gamma)
    if h_cam <= 0 or fp <= 0 or denom <= eps:
        return None
    return im_to_ground(xp, yp, pitch, roll, yaw, x_cam, y_cam, h_cam, fp)


_QUAD_TEMPLATE = '''<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"
     xmlns:gx="http://www.google.com/kml/ext/2.2">
  <Document>
    <name>{name}</name>
    <GroundOverlay>
      <Icon>
        <href>{img_name}</href>
      </Icon>
      <gx:LatLonQuad>
        <coordinates>
          {lon_ll},{lat_ll},0
          {lon_lr},{lat_lr},0
          {lon_ur},{lat_ur},0
          {lon_ul},{lat_ul},0
        </coordinates>
      </gx:LatLonQuad>
    </GroundOverlay>
    <ExtendedData>
      <Data name="rotation_deg">
        <value>{rotation_deg}</value>
      </Data>
      <Data name="image_size">
        <value>{image_size}</value>
      </Data>
    </ExtendedData>
  </Document>
</kml>'''


def write_kml(path, name, img_name, corners_lonlat, extended, mode="quad"):
    """Write the legacy quad layout or a north-up LatLonBox.

    Coordinates are (longitude, latitude), keyed ll/lr/ur/ul or in that order.
    A box describes an already warped PNG: its rotation must remain zero.
    """
    from xml.sax.saxutils import escape, quoteattr
    corners = corners_lonlat if isinstance(corners_lonlat, dict) else dict(zip(('ll', 'lr', 'ur', 'ul'), corners_lonlat))
    values = dict(name=escape(str(name)), img_name=escape(str(img_name)),
                  rotation_deg=escape(str(extended.get('rotation_deg', 0))),
                  image_size=escape(str(extended.get('image_size', ''))))
    for key in ('ll', 'lr', 'ur', 'ul'):
        values['lon_' + key], values['lat_' + key] = corners[key][:2]
    text = _QUAD_TEMPLATE.format(**values)
    if mode == 'box':
        west = min(v[0] for v in corners.values())
        east = max(v[0] for v in corners.values())
        south = min(v[1] for v in corners.values())
        north = max(v[1] for v in corners.values())
        start, end = text.index('      <gx:LatLonQuad>'), text.index('      </gx:LatLonQuad>') + len('      </gx:LatLonQuad>')
        box = ('      <LatLonBox>\n'
               f'        <north>{north}</north>\n        <south>{south}</south>\n'
               f'        <east>{east}</east>\n        <west>{west}</west>\n'
               '        <rotation>0</rotation>\n      </LatLonBox>')
        text = text[:start] + box + text[end:]
    elif mode != 'quad':
        raise ValueError('mode must be quad or box')
    extras = ''.join(f'      <Data name={quoteattr(str(k))}>\n        <value>{escape(str(v))}</value>\n      </Data>\n'
                     for k, v in extended.items() if k not in ('rotation_deg', 'image_size'))
    text = text.replace('    </ExtendedData>', extras + '    </ExtendedData>')
    with open(str(path), 'w', encoding='utf-8') as stream:
        stream.write(text)
    return str(path)


def overlay_single(file, output_dir=None, ground_alt=None, epsg=4498):
    """
    为单张 JPG 生成 KML，坐标算法与 try-kml.py 一致，
    额外在 <ExtendedData> 中存入 yaw 值供前端自动旋转。

    参数:
        file: JPG 文件路径 (Path 对象)
        output_dir: KML 输出目录，默认与 JPG 同目录
    返回:
        生成的 KML 文件路径
    """
    import pyexif
    from PIL import Image
    from pyproj.transformer import Transformer
    from astropy.coordinates import Angle
    import warnings

    file = Path(file)
    print(f'处理: {file.name}')

    img_pil = Image.open(file)
    img_exif = pyexif.ExifEditor(str(file))
    tags = img_exif.getDictTags()

    roll = float(tags['GimbalRollDegree'])
    pitch = float(tags['GimbalPitchDegree'])
    yaw = float(tags['GimbalYawDegree'])
    lat = tags['GPSLatitude']
    lon = tags['GPSLongitude']
    alt = float(tags['GPSAltitude'].split('m')[0]) - (30 if ground_alt is None else ground_alt)

    lat_degrees = Angle(lat).degree
    lon_degrees = Angle(lon).degree

    half_width = img_pil.width / 2
    half_height = img_pil.height / 2

    if epsg == 4498 and not 114 <= lon_degrees <= 120:
        warnings.warn('经度超出 EPSG:4498 的适用范围；可显式指定 epsg', RuntimeWarning)
    epsg_to = epsg
    proj = Transformer.from_crs('epsg:4326', f'epsg:{epsg_to}')
    proj_reverse = Transformer.from_crs(f'epsg:{epsg_to}', 'epsg:4326')

    northing, easting = proj.transform(lat_degrees, lon_degrees)

    half_fov = float(tags['FOV'].split(' ')[0]) / 2
    focal_lengh_pix = half_width / tan(half_fov * D2R)

    # 与 try-kml.py 完全一致的地面投影计算
    x_ul, y_ul = im_to_ground(-half_width, half_height, pitch, roll, yaw,
                              x_cam=easting, y_cam=northing, h_cam=alt, fp=focal_lengh_pix)
    x_ur, y_ur = im_to_ground(half_width, half_height, pitch, roll, yaw,
                              x_cam=easting, y_cam=northing, h_cam=alt, fp=focal_lengh_pix)
    x_ll, y_ll = im_to_ground(-half_width, -half_height, pitch, roll, yaw,
                              x_cam=easting, y_cam=northing, h_cam=alt, fp=focal_lengh_pix)
    x_lr, y_lr = im_to_ground(half_width, -half_height, pitch, roll, yaw,
                              x_cam=easting, y_cam=northing, h_cam=alt, fp=focal_lengh_pix)

    lat_ul, lon_ul = proj_reverse.transform(y_ul, x_ul)
    lat_ur, lon_ur = proj_reverse.transform(y_ur, x_ur)
    lat_ll, lon_ll = proj_reverse.transform(y_ll, x_ll)
    lat_lr, lon_lr = proj_reverse.transform(y_lr, x_lr)

    # image_size 用于前端处理旋转时确定 canvas 尺寸
    image_size = f'{img_pil.width}x{img_pil.height}'

    out_dir = Path(output_dir) if output_dir else file.parent
    kml_path = out_dir / (file.stem + '.kml')
    write_kml(kml_path, file.stem, file.name,
              {'ll': (lon_ll, lat_ll), 'lr': (lon_lr, lat_lr),
               'ur': (lon_ur, lat_ur), 'ul': (lon_ul, lat_ul)},
              {'rotation_deg': yaw, 'image_size': image_size})

    print(f'  偏航: {yaw:.1f}°  补偿角度: {round(yaw / 90) * 90 % 360}°  →  {kml_path.name}')
    return str(kml_path)


if __name__ == '__main__':
    import sys

    if len(sys.argv) > 1:
        path = Path(sys.argv[1])
        if path.is_dir():
            jpgs = list(path.glob('*_V.JPG'))
        else:
            jpgs = [path]
    else:
        p = Path('data/longpath')
        jpgs = list(p.glob('*_V.JPG'))

    for f in jpgs:
        overlay_single(f)
        print()
