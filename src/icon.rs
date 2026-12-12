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
}
