<?php

namespace Tests\Unit\Helper;

use HiEvents\Helper\AuthCookieSameSite;
use Illuminate\Http\Request;
use PHPUnit\Framework\Attributes\DataProvider;
use Tests\TestCase;

class AuthCookieSameSiteTest extends TestCase
{
    public static function requests(): array
    {
        return [
            'a same-origin request gets a lax cookie' => [['Sec-Fetch-Site' => 'same-origin'], 'Lax'],
            'a same-site request gets a lax cookie' => [['Sec-Fetch-Site' => 'same-site', 'Origin' => 'https://app.example.com'], 'Lax'],
            'a cross-site frontend keeps the cookie it could store before the upgrade' => [['Sec-Fetch-Site' => 'cross-site'], 'None'],
            'the fetch site header wins over the origin' => [['Sec-Fetch-Site' => 'same-site', 'Origin' => 'https://tickets.other.com'], 'Lax'],
            'a non-browser client gets a lax cookie' => [[], 'Lax'],
            'a browser without fetch metadata on the api host gets a lax cookie' => [['Origin' => 'https://api.example.com'], 'Lax'],
            'a browser without fetch metadata on another host keeps a storable cookie' => [['Origin' => 'https://tickets.other.com'], 'None'],
            'an unparseable origin gets a lax cookie' => [['Origin' => 'null'], 'Lax'],
        ];
    }

    #[DataProvider('requests')]
    public function test_it_picks_the_strictest_same_site_the_browser_will_store(array $headers, string $expected): void
    {
        $request = Request::create('https://api.example.com/auth/login', 'POST');
        $request->headers->add($headers);

        $this->assertSame($expected, AuthCookieSameSite::forRequest($request));
    }

    public static function secureRequests(): array
    {
        return [
            'an https request gets a secure cookie' => ['https://api.example.com/auth/login', 'http://192.168.1.25:8123', true],
            'an https frontend gets a secure cookie behind an http proxy hop' => ['http://api.internal/auth/login', 'https://tickets.example.com', true],
            'an http lan frontend gets a cookie the browser will store' => ['http://192.168.1.25:8123/api/auth/login', 'http://192.168.1.25:8123', false],
            'a missing frontend url follows the request scheme' => ['http://192.168.1.25:8123/api/auth/login', null, false],
        ];
    }

    #[DataProvider('secureRequests')]
    public function test_it_only_marks_the_cookie_secure_when_the_browser_can_store_it(
        string $requestUrl,
        ?string $frontendUrl,
        bool $expected,
    ): void {
        $request = Request::create($requestUrl, 'POST');

        $this->assertSame($expected, AuthCookieSameSite::secureForRequest($request, $frontendUrl));
    }

    public function test_an_insecure_cookie_never_uses_same_site_none(): void
    {
        $request = Request::create('http://192.168.1.25:8123/api/auth/login', 'POST');
        $request->headers->add(['Sec-Fetch-Site' => 'cross-site']);

        $this->assertSame('Lax', AuthCookieSameSite::forRequest($request, false));
    }
}
