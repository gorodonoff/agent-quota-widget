/// Generates a recognizable 32x32 RGBA rounded badge icon with 3 bold quota meter bars
/// (emerald, amber, coral) inside a dark-slate shield framed by a bright cyan rim.
pub fn build_tray_icon_rgba() -> (Vec<u8>, u32, u32) {
    const SIZE: u32 = 32;
    let mut rgba = vec![0u8; (SIZE * SIZE * 4) as usize];

    let inside_rounded_rect = |x: i32, y: i32, min: i32, max: i32, radius: i32| -> bool {
        if x < min || x > max || y < min || y > max {
            return false;
        }
        let dx = (min + radius - x).max(0).max(x - (max - radius));
        let dy = (min + radius - y).max(0).max(y - (max - radius));
        dx * dx + dy * dy <= radius * radius
    };

    let bg: [u8; 4] = [0x0F, 0x17, 0x2A, 0xFF];       // #0F172A deep slate
    let rim: [u8; 4] = [0x38, 0xBD, 0xF8, 0xFF];      // #38BDF8 cyan accent rim
    let track: [u8; 4] = [0x1E, 0x29, 0x3B, 0xFF];    // #1E293B subtle meter slot
    let bar_green: [u8; 4] = [0x10, 0xB9, 0x81, 0xFF]; // #10B981
    let bar_amber: [u8; 4] = [0xF5, 0x9E, 0x0B, 0xFF]; // #F59E0B
    let bar_coral: [u8; 4] = [0xF4, 0x3F, 0x5E, 0xFF]; // #F43F5E

    let bars: [(i32, i32, i32, [u8; 4]); 3] = [
        (6, 10, 15, bar_green),  // short quota bar (left)
        (13, 17, 10, bar_amber), // mid quota bar (center)
        (20, 24, 6, bar_coral),  // tall quota bar (right)
    ];

    for y in 0..SIZE as i32 {
        for x in 0..SIZE as i32 {
            let mut pixel = [0u8, 0, 0, 0];
            if inside_rounded_rect(x, y, 1, 30, 7) {
                pixel = if inside_rounded_rect(x, y, 3, 28, 5) {
                    bg
                } else {
                    rim
                };

                if (6..=25).contains(&y) {
                    for &(x0, x1, top_y, color) in &bars {
                        if (x0..=x1).contains(&x) {
                            let is_corner = (x == x0 || x == x1) && (y == 6 || y == 25);
                            if !is_corner {
                                pixel = if y >= top_y { color } else { track };
                            }
                            break;
                        }
                    }
                }
            }
            let idx = ((y as u32 * SIZE + x as u32) * 4) as usize;
            rgba[idx..idx + 4].copy_from_slice(&pixel);
        }
    }

    (rgba, SIZE, SIZE)
}

/// Builds a 32x32 32-bit BGRA `.ico` file directly from the generated RGBA icon.
pub fn build_ico_bytes() -> Vec<u8> {
    let (rgba, width, height) = build_tray_icon_rgba();
    let w = width as usize;
    let h = height as usize;
    let xor_len = w * h * 4;
    let and_row_bytes = ((w + 31) / 32) * 4;
    let and_len = and_row_bytes * h;
    let dib_header_len = 40usize;
    let image_bytes = dib_header_len + xor_len + and_len;
    let image_offset = 6usize + 16usize;

    let mut out = Vec::with_capacity(image_offset + image_bytes);

    // ICONDIR (6 bytes)
    out.extend_from_slice(&[0, 0, 1, 0, 1, 0]);

    // ICONDIRENTRY (16 bytes)
    out.push(if width >= 256 { 0 } else { width as u8 });
    out.push(if height >= 256 { 0 } else { height as u8 });
    out.push(0); // color count
    out.push(0); // reserved
    out.extend_from_slice(&1u16.to_le_bytes()); // planes
    out.extend_from_slice(&32u16.to_le_bytes()); // bit count
    out.extend_from_slice(&(image_bytes as u32).to_le_bytes());
    out.extend_from_slice(&(image_offset as u32).to_le_bytes());

    // BITMAPINFOHEADER (40 bytes)
    out.extend_from_slice(&(dib_header_len as u32).to_le_bytes());
    out.extend_from_slice(&(width as i32).to_le_bytes());
    out.extend_from_slice(&((height * 2) as i32).to_le_bytes()); // XOR + AND height
    out.extend_from_slice(&1u16.to_le_bytes()); // biPlanes
    out.extend_from_slice(&32u16.to_le_bytes()); // biBitCount
    out.extend_from_slice(&0u32.to_le_bytes()); // biCompression = BI_RGB
    out.extend_from_slice(&((xor_len + and_len) as u32).to_le_bytes()); // biSizeImage
    out.extend_from_slice(&0i32.to_le_bytes()); // biXPelsPerMeter
    out.extend_from_slice(&0i32.to_le_bytes()); // biYPelsPerMeter
    out.extend_from_slice(&0u32.to_le_bytes()); // biClrUsed
    out.extend_from_slice(&0u32.to_le_bytes()); // biClrImportant

    // XOR mask: bottom-up rows in BGRA order
    for y in (0..h).rev() {
        for x in 0..w {
            let idx = (y * w + x) * 4;
            out.push(rgba[idx + 2]);
            out.push(rgba[idx + 1]);
            out.push(rgba[idx]);
            out.push(rgba[idx + 3]);
        }
    }

    // AND mask: zeroed since alpha channel carries transparency
    out.resize(out.len() + and_len, 0);

    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tray_icon_rgba_has_valid_dimensions_transparent_corners_and_three_bar_colors() {
        let (rgba, w, h) = build_tray_icon_rgba();
        assert_eq!((w, h), (32, 32));
        assert_eq!(rgba.len(), (32 * 32 * 4) as usize);

        // Top-left corner pixel is transparent.
        assert_eq!(&rgba[0..4], &[0, 0, 0, 0]);

        let px = |x: u32, y: u32| -> &[u8] {
            let idx = ((y * w + x) * 4) as usize;
            &rgba[idx..idx + 4]
        };

        // Rim pixel at top edge center.
        assert_eq!(px(16, 1), &[0x38, 0xBD, 0xF8, 0xFF]);
        // Distinct green, amber, and coral bar pixels.
        assert_eq!(px(8, 20), &[0x10, 0xB9, 0x81, 0xFF]);
        assert_eq!(px(15, 20), &[0xF5, 0x9E, 0x0B, 0xFF]);
        assert_eq!(px(22, 20), &[0xF4, 0x3F, 0x5E, 0xFF]);
    }

    #[test]
    fn ico_bytes_has_valid_header_and_size() {
        let ico = build_ico_bytes();
        assert_eq!(&ico[0..6], &[0, 0, 1, 0, 1, 0]);
        assert_eq!(ico[6], 32);
        assert_eq!(ico[7], 32);
        assert_eq!(ico.len(), 22 + 40 + 4096 + 128);
        let dib_size = u32::from_le_bytes([ico[22], ico[23], ico[24], ico[25]]);
        let dib_w = i32::from_le_bytes([ico[26], ico[27], ico[28], ico[29]]);
        let dib_h = i32::from_le_bytes([ico[30], ico[31], ico[32], ico[33]]);
        assert_eq!(dib_size, 40);
        assert_eq!(dib_w, 32);
        assert_eq!(dib_h, 64);
    }
}
