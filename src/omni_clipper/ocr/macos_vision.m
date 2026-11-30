/* Native macOS Apple Vision offline OCR helper for OmniClipper.
 * Supports Simplified/Traditional Chinese, Cantonese, English, Japanese, Korean.
 * Input: file paths in argv[1..N]. Output: JSON array on stdout.
 */
#import <Foundation/Foundation.h>
#import <Vision/Vision.h>
#import <ImageIO/ImageIO.h>

int main(int argc, const char * argv[]) {
    @autoreleasepool {
        NSMutableArray *results = [NSMutableArray array];
        NSArray<NSString *> *preferredLangs = @[@"zh-Hans", @"zh-Hant", @"en-US", @"ja-JP", @"ko-KR"];

        for (int i = 1; i < argc; i++) {
            NSString *path = [NSString stringWithUTF8String:argv[i]];
            NSURL *fileURL = [NSURL fileURLWithPath:path];
            CGImageSourceRef source = CGImageSourceCreateWithURL((__bridge CFURLRef)fileURL, NULL);
            if (!source) {
                [results addObject:@{@"path": path, @"ok": @NO, @"text": @"", @"error": @"cannot_open_image"}];
                continue;
            }
            CGImageRef cgImage = CGImageSourceCreateImageAtIndex(source, 0, NULL);
            CFRelease(source);
            if (!cgImage) {
                [results addObject:@{@"path": path, @"ok": @NO, @"text": @"", @"error": @"cannot_decode_image"}];
                continue;
            }

            __block NSMutableArray<NSString *> *lines = [NSMutableArray array];
            __block NSString *errMsg = nil;

            VNRecognizeTextRequest *request = [[VNRecognizeTextRequest alloc] initWithCompletionHandler:^(VNRequest *req, NSError *error) {
                if (error) {
                    errMsg = [error localizedDescription];
                    return;
                }
                for (VNRecognizedTextObservation *obs in req.results) {
                    VNRecognizedText *top = [[obs topCandidates:1] firstObject];
                    if (top && top.string.length > 0) {
                        [lines addObject:top.string];
                    }
                }
            }];
            request.recognitionLevel = VNRequestTextRecognitionLevelAccurate;
            request.usesLanguageCorrection = YES;
            request.recognitionLanguages = preferredLangs;

            NSError *handlerErr = nil;
            VNImageRequestHandler *handler = [[VNImageRequestHandler alloc] initWithCGImage:cgImage options:@{}];
            BOOL ok = [handler performRequests:@[request] error:&handlerErr];
            CGImageRelease(cgImage);

            if (!ok || handlerErr || errMsg) {
                NSString *msg = errMsg ?: ([handlerErr localizedDescription] ?: @"vision_failed");
                [results addObject:@{@"path": path, @"ok": @NO, @"text": @"", @"error": msg}];
            } else {
                NSString *joined = [lines componentsJoinedByString:@"\n"];
                [results addObject:@{@"path": path, @"ok": @YES, @"text": joined}];
            }
        }

        NSError *jsonErr = nil;
        NSData *jsonData = [NSJSONSerialization dataWithJSONObject:results options:0 error:&jsonErr];
        if (jsonData) {
            fwrite(jsonData.bytes, 1, jsonData.length, stdout);
            fwrite("\n", 1, 1, stdout);
            return 0;
        }
        fprintf(stderr, "JSON serialization failed\n");
        return 1;
    }
}
